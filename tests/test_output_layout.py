import base64
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from mutagen.oggvorbis import OggVorbis

try:
    from test_audio_tagger import _OGG_VORBIS_BASE64
except ModuleNotFoundError:
    from tests.test_audio_tagger import _OGG_VORBIS_BASE64

from audio_metadata import AudioFile
from audio_tagger import atomic_tag_file, build_comments, inspect_tags
from errors import DownloadError
from output_layout import (
    LEGACY_MANIFEST_FILENAME,
    MANIFEST_VERSION,
    PLAYLIST_FILENAME,
    UNCATEGORIZED_ALBUM,
    cleanup_stale_destinations,
    plan_output_layout,
    sanitize_album_directory,
    write_manifest,
    write_playlist,
)

RELEASE_ONE = "11111111-1111-4111-8111-111111111111"
RELEASE_TWO = "22222222-2222-4222-8222-222222222222"


def audio(
    filename="Track.ogg",
    title="Track",
    albums=(),
    release_ids=(),
    track_numbers=(),
    disc_numbers=(),
):
    return AudioFile(
        source_title=f"File:{filename}",
        page_title=f"File:{filename}",
        url=f"https://oldschool.runescape.wiki/images/{filename}",
        filename=filename,
        mime="application/ogg",
        expected_size=4,
        title=title,
        artist="Composer",
        album="; ".join(albums),
        albums=tuple(albums),
        musicbrainz_albumid=release_ids[0] if release_ids else "",
        musicbrainz_albumids=tuple(release_ids),
        track_numbers=tuple(track_numbers),
        disc_numbers=tuple(disc_numbers),
        remote_sha1="a" * 40,
    )


class OutputLayoutTests(unittest.TestCase):
    def setUp(self):
        patcher = patch(
            "output_layout.get_output_manifest_path",
            side_effect=lambda output_dir: Path(output_dir) / ".cache" / "manifest.json",
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_sanitized_paths_preserve_explicit_album_and_unresolved_state(self):
        explicit = audio(albums=("RuneScape: A/B",))
        unresolved = audio("Other.ogg")
        layout = plan_output_layout([explicit, unresolved])

        explicit_destination = layout.sources[0].destinations[0]
        self.assertEqual(explicit_destination.directory_name, "RuneScape- A-B")
        self.assertEqual(explicit_destination.audio.album, "RuneScape: A/B")
        unresolved_destination = layout.sources[1].destinations[0]
        self.assertEqual(
            unresolved_destination.effective_album, UNCATEGORIZED_ALBUM
        )
        self.assertEqual(
            unresolved_destination.directory_name, "RuneScape- Uncategorized"
        )
        self.assertEqual(unresolved_destination.audio.album, "")
        self.assertEqual(unresolved_destination.audio.albums, ())

    def test_album_and_output_collisions_are_rejected(self):
        with self.assertRaisesRegex(DownloadError, "directory collision"):
            plan_output_layout(
                [audio("One.ogg", albums=("A:B",)), audio("Two.ogg", albums=("A/B",))]
            )
        for filename in ("../Track.ogg", ".ogg", "..ogg"):
            with self.subTest(filename=filename):
                with self.assertRaisesRegex(DownloadError, "Unsafe output audio filename"):
                    plan_output_layout([audio(filename)])
        with self.assertRaisesRegex(DownloadError, "Output path collision"):
            plan_output_layout(
                [
                    audio("Track.ogg", albums=("Same",)),
                    audio("track.ogg", albums=("Same",)),
                ]
            )

    def test_multi_album_destinations_have_independent_single_album_tags(self):
        record = audio(
            albums=("Album One", "Album Two"),
            release_ids=(RELEASE_ONE, RELEASE_TWO),
            track_numbers=("3", "7"),
            disc_numbers=("1", "2"),
        )
        layout = plan_output_layout([record])
        first, second = layout.sources[0].destinations

        self.assertEqual(first.audio.album, "Album One")
        self.assertEqual(first.audio.albums, ("Album One",))
        self.assertEqual(first.audio.musicbrainz_albumids, (RELEASE_ONE,))
        self.assertEqual(first.audio.track_numbers, ("3",))
        self.assertEqual(first.audio.disc_numbers, ("1",))
        self.assertTrue(first.primary)
        self.assertEqual(second.audio.album, "Album Two")
        self.assertEqual(second.audio.musicbrainz_albumids, (RELEASE_TWO,))
        self.assertEqual(second.audio.track_numbers, ("7",))
        self.assertEqual(second.audio.disc_numbers, ("2",))
        self.assertFalse(second.primary)

    def test_playlist_is_alphabetical_by_title_with_deterministic_ties(self):
        records = [
            audio("Z.ogg", "beta", albums=("Z Album",), track_numbers=("1",)),
            audio("A.ogg", "Alpha", albums=("A Album",), track_numbers=("9",)),
            audio("B.ogg", "alpha", albums=("B Album",)),
            audio(
                "Multi.ogg",
                "Gamma",
                albums=("First Wiki Album", "Second Wiki Album"),
                release_ids=(RELEASE_ONE, RELEASE_TWO),
            ),
        ]
        with tempfile.TemporaryDirectory() as directory:
            layout = plan_output_layout(records)
            count = write_playlist(directory, layout)
            lines = (Path(directory) / PLAYLIST_FILENAME).read_text(
                encoding="utf-8"
            ).splitlines()

        self.assertEqual(count, 4)
        self.assertEqual(
            lines,
            [
                "A Album/A.ogg",
                "B Album/B.ogg",
                "Z Album/Z.ogg",
                "First Wiki Album/Multi.ogg",
            ],
        )
        self.assertNotIn("Second Wiki Album/Multi.ogg", lines)

    def test_legacy_root_manifest_migrates_to_cache_after_cleanup(self):
        bytes_ = base64.b64decode(_OGG_VORBIS_BASE64)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            old_layout = plan_output_layout([audio(albums=("Old Album",))])
            new_layout = plan_output_layout([audio(albums=("New Album",))])
            for layout in (old_layout, new_layout):
                destination = layout.destinations[0]
                path = root / destination.relative_path
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(bytes_)
                atomic_tag_file(
                    path,
                    build_comments(source_sha1=destination.audio.remote_sha1),
                )

            write_manifest(root, old_layout)
            cache_path = root / ".cache" / "manifest.json"
            payload = json.loads(cache_path.read_text(encoding="utf-8"))
            payload["version"] = 1
            payload.pop("output_root")
            legacy_path = root / LEGACY_MANIFEST_FILENAME
            legacy_path.write_text(json.dumps(payload), encoding="utf-8")
            cache_path.unlink()

            self.assertEqual(cleanup_stale_destinations(root, new_layout), 1)
            self.assertFalse((root / old_layout.destinations[0].relative_path).exists())
            write_manifest(root, new_layout)

            self.assertFalse(legacy_path.exists())
            cached = json.loads(cache_path.read_text(encoding="utf-8"))
            self.assertEqual(cached["version"], MANIFEST_VERSION)
            self.assertEqual(cached["output_root"], str(root.resolve()))
            self.assertEqual(len(cached["files"]), 1)
            self.assertTrue((root / new_layout.destinations[0].relative_path).exists())

    def test_manifest_cleanup_removes_only_unchanged_managed_destinations(self):
        bytes_ = base64.b64decode(_OGG_VORBIS_BASE64)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            old_layout = plan_output_layout([audio(albums=("Old Album",))])
            destination = old_layout.destinations[0]
            path = root / destination.relative_path
            path.parent.mkdir(parents=True)
            path.write_bytes(bytes_)
            atomic_tag_file(
                path,
                build_comments(
                    title=destination.audio.title,
                    album=destination.audio.album,
                    source_sha1=destination.audio.remote_sha1,
                ),
            )
            write_manifest(root, old_layout)
            new_layout = plan_output_layout([audio(albums=("New Album",))])

            self.assertEqual(cleanup_stale_destinations(root, new_layout), 1)
            self.assertFalse(path.exists())

            path.parent.mkdir(parents=True)
            path.write_bytes(bytes_)
            atomic_tag_file(
                path,
                build_comments(source_sha1=destination.audio.remote_sha1),
            )
            write_manifest(root, old_layout)
            ogg = OggVorbis(path)
            ogg.tags["X_LOCAL_CHANGE"] = "preserve me"
            ogg.save()
            with self.assertRaisesRegex(DownloadError, "Preserved changed"):
                cleanup_stale_destinations(root, new_layout)
            self.assertTrue(path.exists())
            self.assertTrue((root / ".cache" / "manifest.json").exists())
            self.assertFalse((root / LEGACY_MANIFEST_FILENAME).exists())

    def test_manifest_cleanup_preserves_unmanaged_file_with_matching_bytes(self):
        bytes_ = base64.b64decode(_OGG_VORBIS_BASE64)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            old_layout = plan_output_layout([audio(albums=("Old Album",))])
            destination = old_layout.destinations[0]
            path = root / destination.relative_path
            path.parent.mkdir(parents=True)
            path.write_bytes(bytes_)
            write_manifest(root, old_layout)
            new_layout = plan_output_layout([audio(albums=("New Album",))])

            with self.assertRaisesRegex(DownloadError, "Preserved changed"):
                cleanup_stale_destinations(root, new_layout)

            self.assertEqual(path.read_bytes(), bytes_)

    def test_case_only_rename_never_deletes_the_live_file(self):
        bytes_ = base64.b64decode(_OGG_VORBIS_BASE64)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            old_layout = plan_output_layout(
                [audio("Track.ogg", albums=("Album",))]
            )
            destination = old_layout.destinations[0]
            path = root / destination.relative_path
            path.parent.mkdir(parents=True)
            path.write_bytes(bytes_)
            atomic_tag_file(
                path, build_comments(source_sha1=destination.audio.remote_sha1)
            )
            write_manifest(root, old_layout)
            new_layout = plan_output_layout(
                [audio("track.ogg", albums=("Album",))]
            )

            self.assertEqual(cleanup_stale_destinations(root, new_layout), 0)
            self.assertTrue(path.exists())

    def test_root_artifact_names_are_reserved_before_output_mutation(self):
        for album in (PLAYLIST_FILENAME, LEGACY_MANIFEST_FILENAME):
            with self.subTest(album=album):
                with self.assertRaisesRegex(DownloadError, "root output artifact"):
                    plan_output_layout([audio(albums=(album,))])

    def test_leading_hash_is_sanitized_for_m3u8(self):
        self.assertEqual(sanitize_album_directory("#Mix"), "-Mix")
        layout = plan_output_layout([audio(albums=("#Mix",))])
        self.assertEqual(layout.playlist_paths(), ("-Mix/Track.ogg",))
        self.assertFalse(layout.playlist_paths()[0].startswith("#"))

    def test_manifest_rejects_windows_traversal_and_drive_paths(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            layout = plan_output_layout([audio(albums=("Album",))])
            destination = root / layout.destinations[0].relative_path
            destination.parent.mkdir(parents=True)
            destination.write_bytes(b"test audio")
            write_manifest(root, layout)
            manifest_path = root / ".cache" / "manifest.json"
            original = json.loads(manifest_path.read_text(encoding="utf-8"))
            for malicious in (
                "Album/..\\..\\outside.ogg",
                "C:/outside.ogg",
                "Album/./Track.ogg",
                "Album//Track.ogg",
            ):
                with self.subTest(path=malicious):
                    payload = dict(original)
                    payload["files"] = [dict(original["files"][0])]
                    payload["files"][0]["path"] = malicious
                    manifest_path.write_text(json.dumps(payload), encoding="utf-8")
                    with self.assertRaisesRegex(DownloadError, "Unsafe output manifest"):
                        cleanup_stale_destinations(root, plan_output_layout([]))

    def test_reserved_and_traversal_album_names_are_safe(self):
        self.assertEqual(sanitize_album_directory("CON"), "-CON")
        for unsafe in ("..", "   "):
            with self.subTest(unsafe=unsafe):
                with self.assertRaises(DownloadError):
                    sanitize_album_directory(unsafe)


if __name__ == "__main__":
    unittest.main()
