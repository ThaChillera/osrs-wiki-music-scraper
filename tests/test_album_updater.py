import base64
import hashlib
import os
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import MagicMock, patch

from mutagen.oggvorbis import OggVorbis

try:
    from test_audio_tagger import _OGG_VORBIS_BASE64
except ModuleNotFoundError:
    from tests.test_audio_tagger import _OGG_VORBIS_BASE64

from audio_metadata import AudioFile
from audio_tagger import (
    MANAGED_COMMENT,
    MANAGED_VERSION_COMMENT,
    TaggingError,
    atomic_tag_file,
    build_comments,
    inspect_tags,
)
from audio_updater import update_album_files, update_audio_file
from errors import DownloadError
from output_layout import plan_output_layout

RELEASE_ONE = "11111111-1111-4111-8111-111111111111"
RELEASE_TWO = "22222222-2222-4222-8222-222222222222"


def response_with(payload):
    response = MagicMock()
    response.__enter__.return_value = response
    response.status_code = 200
    response.headers = {}
    response.iter_content.return_value = [payload]
    return response


class AlbumUpdaterTests(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary_directory.name)
        self.bytes = base64.b64decode(_OGG_VORBIS_BASE64)
        self.sha1 = hashlib.sha1(self.bytes).hexdigest()
        self.audio = AudioFile(
            source_title="File:Track.ogg",
            page_title="File:Track.ogg",
            url="https://oldschool.runescape.wiki/images/Track.ogg",
            filename="Track.ogg",
            mime="application/ogg",
            expected_size=len(self.bytes),
            title="Track",
            artist="Composer",
            album="Album One; Album Two",
            albums=("Album One", "Album Two"),
            musicbrainz_albumid=RELEASE_ONE,
            musicbrainz_albumids=(RELEASE_ONE, RELEASE_TWO),
            track_numbers=("3", "7"),
            disc_numbers=("1", "2"),
            remote_sha1=self.sha1,
        )
        self.layout = plan_output_layout([self.audio])
        self.planned = self.layout.sources[0]
        self.destinations = tuple(
            (destination.audio, destination.relative_path)
            for destination in self.planned.destinations
        )
        self.session = MagicMock()

    def tearDown(self):
        self.temporary_directory.cleanup()

    def write_flat(self):
        path = self.root / self.audio.filename
        path.write_bytes(self.bytes)
        return path

    def test_flat_multi_album_migration_is_local_and_independent(self):
        flat = self.write_flat()
        result = update_album_files(
            self.session, self.audio, self.destinations, self.root
        )

        self.assertEqual(result, ("migrated", "migrated"))
        self.session.get.assert_not_called()
        self.assertFalse(flat.exists())
        paths = [self.root / relative for _, relative in self.destinations]
        self.assertTrue(all(path.is_file() for path in paths))
        self.assertFalse(os.path.samefile(*paths))
        for index, path in enumerate(paths):
            state = inspect_tags(path)
            self.assertEqual(state.source_sha1, self.sha1)
            self.assertEqual(
                state.values["ALBUM"], (self.audio.albums[index],)
            )
            self.assertEqual(
                state.values["MUSICBRAINZ_ALBUMID"],
                (self.audio.musicbrainz_albumids[index],),
            )
            self.assertEqual(
                state.values["TRACKNUMBER"], (self.audio.track_numbers[index],)
            )
            self.assertEqual(
                state.values["DISCNUMBER"], (self.audio.disc_numbers[index],)
            )
            self.assertNotIn("ALBUMARTIST", OggVorbis(path).tags)

        mtimes = [path.stat().st_mtime_ns for path in paths]
        second = update_album_files(
            self.session, self.audio, self.destinations, self.root
        )
        self.assertEqual(second, ("skipped", "skipped"))
        self.assertEqual([path.stat().st_mtime_ns for path in paths], mtimes)
        self.session.get.assert_not_called()

    def test_missing_multi_album_source_downloads_exactly_once(self):
        self.session.get.return_value = response_with(self.bytes)
        result = update_album_files(
            self.session, self.audio, self.destinations, self.root
        )

        self.assertEqual(result, ("downloaded", "copied"))
        self.assertEqual(self.session.get.call_count, 1)
        self.assertEqual(
            len(list(self.root.glob("*/*.ogg"))),
            2,
        )

    def test_version_one_managed_flat_file_migrates_without_download(self):
        flat = self.write_flat()
        atomic_tag_file(flat, build_comments(source_sha1=self.sha1))
        ogg = OggVorbis(flat)
        ogg.tags[MANAGED_COMMENT] = "1"
        ogg.tags[MANAGED_VERSION_COMMENT] = "1"
        ogg.save()

        result = update_album_files(
            self.session, self.audio, self.destinations, self.root
        )

        self.assertEqual(result, ("migrated", "migrated"))
        self.assertFalse(flat.exists())
        self.session.get.assert_not_called()

    def test_staging_failure_preserves_flat_and_all_destinations(self):
        flat = self.write_flat()
        original_flat = flat.read_bytes()
        with patch(
            "audio_updater.write_tags_verified",
            side_effect=(None, TaggingError("injected staging failure")),
        ):
            with self.assertRaisesRegex(TaggingError, "injected staging"):
                update_album_files(
                    self.session, self.audio, self.destinations, self.root
                )

        self.assertEqual(flat.read_bytes(), original_flat)
        self.assertEqual(list(self.root.glob("*/*.ogg")), [])
        self.session.get.assert_not_called()

    def test_promotion_failure_rolls_back_and_preserves_flat(self):
        flat = self.write_flat()
        original_flat = flat.read_bytes()
        real_replace = os.replace
        second_destination = self.root / self.destinations[1][1]
        failed = False

        def fail_second_promotion(source, destination):
            nonlocal failed
            if (
                not failed
                and Path(destination) == second_destination
                and ".tmp.ogg" in Path(source).name
            ):
                failed = True
                raise OSError("injected promotion failure")
            return real_replace(source, destination)

        with patch("audio_updater.os.replace", side_effect=fail_second_promotion):
            with self.assertRaises(OSError):
                update_album_files(
                    self.session, self.audio, self.destinations, self.root
                )

        self.assertTrue(failed)
        self.assertEqual(flat.read_bytes(), original_flat)
        self.assertEqual(list(self.root.glob("*/*.ogg")), [])

    def test_promotion_failure_restores_preexisting_destination(self):
        flat = self.write_flat()
        original_flat = flat.read_bytes()
        first_destination = self.root / self.destinations[0][1]
        first_destination.parent.mkdir(parents=True)
        first_destination.write_bytes(self.bytes)
        original_destination = first_destination.read_bytes()
        second_destination = self.root / self.destinations[1][1]
        real_replace = os.replace
        failed = False

        def fail_second_promotion(source, destination):
            nonlocal failed
            if (
                not failed
                and Path(destination) == second_destination
                and ".tmp.ogg" in Path(source).name
            ):
                failed = True
                raise OSError("injected promotion failure")
            return real_replace(source, destination)

        with patch("audio_updater.os.replace", side_effect=fail_second_promotion):
            with self.assertRaises(OSError):
                update_album_files(
                    self.session, self.audio, self.destinations, self.root
                )

        self.assertTrue(failed)
        self.assertEqual(flat.read_bytes(), original_flat)
        self.assertEqual(first_destination.read_bytes(), original_destination)
        self.assertFalse(second_destination.exists())

    def test_failed_restore_preserves_backup_and_reports_its_path(self):
        flat = self.write_flat()
        first_destination = self.root / self.destinations[0][1]
        first_destination.parent.mkdir(parents=True)
        first_destination.write_bytes(self.bytes)
        original_destination = first_destination.read_bytes()
        second_destination = self.root / self.destinations[1][1]
        real_replace = os.replace
        failed_promotion = False

        def fail_promotion_and_restore(source, destination):
            nonlocal failed_promotion
            source = Path(source)
            destination = Path(destination)
            if (
                not failed_promotion
                and destination == second_destination
                and ".tmp.ogg" in source.name
            ):
                failed_promotion = True
                raise OSError("injected promotion failure")
            if destination == first_destination and ".backup.ogg" in source.name:
                raise OSError("injected restore failure")
            return real_replace(source, destination)

        with patch("audio_updater.os.replace", side_effect=fail_promotion_and_restore):
            with self.assertRaisesRegex(DownloadError, "rollback was incomplete") as raised:
                update_album_files(
                    self.session, self.audio, self.destinations, self.root
                )

        backups = list(first_destination.parent.glob(".*.backup.ogg"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_bytes(), original_destination)
        self.assertIn(str(backups[0]), str(raised.exception))
        self.assertTrue(flat.exists())

    def test_output_root_confinement_rejects_traversal_and_absolute_paths(self):
        for destination in (Path("../outside.ogg"), self.root / "absolute.ogg"):
            with self.subTest(destination=destination):
                with self.assertRaisesRegex(DownloadError, "Unsafe output destination"):
                    update_album_files(
                        self.session,
                        self.audio,
                        ((self.destinations[0][0], destination),),
                        self.root,
                    )
        self.session.get.assert_not_called()

        malicious_source = replace(self.audio, filename="../outside.ogg")
        with self.assertRaisesRegex(DownloadError, "Unsafe audio filename"):
            update_album_files(
                self.session, malicious_source, self.destinations, self.root
            )
        self.session.get.assert_not_called()

    def test_downloader_rejects_malicious_per_destination_filename(self):
        malicious_audio = replace(
            self.destinations[0][0], filename="../outside.ogg"
        )
        with self.assertRaisesRegex(DownloadError, "Unsafe audio filename"):
            update_album_files(
                self.session,
                self.audio,
                ((malicious_audio, Path("Album/Track.ogg")),),
                self.root,
            )

        outside = self.root / "outside.ogg"
        outside.write_bytes(b"preserve")
        with self.assertRaisesRegex(DownloadError, "Unsafe audio filename"):
            update_audio_file(
                self.session,
                malicious_audio,
                self.root,
                destination=Path("Album/Track.ogg"),
            )
        self.assertEqual(outside.read_bytes(), b"preserve")
        self.session.get.assert_not_called()

    def test_legacy_conflict_is_not_bypassed_by_download(self):
        flat = self.write_flat()
        ogg = OggVorbis(flat)
        ogg.tags["X_LOCAL"] = "modified"
        ogg.save()
        original = flat.read_bytes()

        with self.assertRaisesRegex(DownloadError, "Legacy file conflict"):
            update_album_files(
                self.session, self.audio, self.destinations, self.root
            )

        self.assertEqual(flat.read_bytes(), original)
        self.session.get.assert_not_called()


if __name__ == "__main__":
    unittest.main()
