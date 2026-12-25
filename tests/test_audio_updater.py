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
    TaggingError,
    atomic_tag_file,
    build_comments,
    inspect_tags,
)
from audio_updater import update_audio_file
from errors import DownloadError


def response_with(chunks, status=200):
    response = MagicMock()
    response.__enter__.return_value = response
    response.status_code = status
    response.headers = {}
    response.iter_content.return_value = chunks
    return response


class AudioUpdaterTests(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.directory = Path(self.temporary_directory.name)
        self.destination = self.directory / "Track.ogg"
        self.legacy_bytes = base64.b64decode(_OGG_VORBIS_BASE64)
        self.destination.write_bytes(self.legacy_bytes)
        self.legacy_sha1 = hashlib.sha1(self.legacy_bytes).hexdigest()
        self.audio = AudioFile(
            source_title="File:Track.ogg",
            page_title="File:Track.ogg",
            url="https://oldschool.runescape.wiki/images/Track.ogg",
            filename="Track.ogg",
            mime="application/ogg",
            expected_size=len(self.legacy_bytes),
            title="Track",
            artist="Composer",
            remote_sha1=self.legacy_sha1,
        )
        self.session = MagicMock()

    def tearDown(self):
        self.temporary_directory.cleanup()

    def remote_variant(self):
        """Return different, valid original Ogg bytes with an unmanaged tag."""
        variant = self.directory / "variant.ogg"
        variant.write_bytes(self.legacy_bytes)
        audio = OggVorbis(variant)
        audio.tags["X_REMOTE"] = "new remote version"
        audio.save()
        return variant.read_bytes()

    def use_remote_response(self, payload):
        self.session.get.return_value = response_with([payload[:100], payload[100:]])

    def test_legacy_match_tags_with_zero_audio_requests_then_second_run_skips(self):
        result = update_audio_file(self.session, self.audio, self.directory)

        self.assertEqual(result, "tagged")
        self.session.get.assert_not_called()
        state = inspect_tags(self.destination)
        self.assertTrue(state.managed)
        self.assertEqual(state.source_sha1, self.legacy_sha1)
        self.assertEqual(state.values["TITLE"], ("Track",))
        self.assertEqual(state.values["ARTIST"], ("Composer",))
        self.assertEqual(state.values["ALBUM"], ())
        self.assertEqual(state.values["MUSICBRAINZ_ALBUMID"], ())
        self.assertNotEqual(self.destination.stat().st_size, len(self.legacy_bytes))

        fixed_mtime = 1_600_000_000_000_000_000
        os.utime(self.destination, ns=(fixed_mtime, fixed_mtime))
        tagged_bytes = self.destination.read_bytes()
        second = update_audio_file(self.session, self.audio, self.directory)
        self.assertEqual(second, "skipped")
        self.assertEqual(self.destination.stat().st_mtime_ns, fixed_mtime)
        self.assertEqual(self.destination.read_bytes(), tagged_bytes)
        self.session.get.assert_not_called()

    def test_multi_release_file_is_tagged_then_skipped_without_rewrite(self):
        release_ids = (
            "de52defd-ba55-457b-ae69-08d295ec7f48",
            "de5be477-0c6e-42bd-8ee4-47c3a72ef744",
        )
        audio = replace(
            self.audio,
            musicbrainz_albumid=release_ids[0],
            musicbrainz_albumids=release_ids,
        )

        first = update_audio_file(self.session, audio, self.directory)

        self.assertEqual(first, "tagged")
        self.assertEqual(
            inspect_tags(self.destination).values["MUSICBRAINZ_ALBUMID"],
            release_ids,
        )
        fixed_mtime = 1_600_000_000_000_000_000
        os.utime(self.destination, ns=(fixed_mtime, fixed_mtime))
        second = update_audio_file(self.session, audio, self.directory)
        self.assertEqual(second, "skipped")
        self.assertEqual(self.destination.stat().st_mtime_ns, fixed_mtime)
        self.session.get.assert_not_called()

    def test_legacy_hash_mismatch_is_preserved_and_reported(self):
        original = self.destination.read_bytes()
        changed = replace(self.audio, remote_sha1="0" * 40)

        with self.assertRaisesRegex(DownloadError, "Legacy file conflict"):
            update_audio_file(self.session, changed, self.directory)

        self.assertEqual(self.destination.read_bytes(), original)
        self.session.get.assert_not_called()

    def test_managed_file_skips_despite_size_change_and_url_change(self):
        atomic_tag_file(
            self.destination,
            build_comments(
                title=self.audio.title,
                artist=self.audio.artist,
                source_sha1=self.audio.remote_sha1,
            ),
        )
        self.assertNotEqual(self.destination.stat().st_size, self.audio.expected_size)
        before = self.destination.read_bytes()
        fixed_mtime = 1_600_000_000_000_000_000
        os.utime(self.destination, ns=(fixed_mtime, fixed_mtime))
        changed_url = replace(
            self.audio,
            url=self.audio.url + "?new-url-same-content",
        )

        result = update_audio_file(self.session, changed_url, self.directory)

        self.assertEqual(result, "skipped")
        self.assertEqual(self.destination.read_bytes(), before)
        self.assertEqual(self.destination.stat().st_mtime_ns, fixed_mtime)
        self.session.get.assert_not_called()

    def test_metadata_only_change_retags_locally_without_download(self):
        update_audio_file(self.session, self.audio, self.directory)
        changed = replace(self.audio, artist="New Composer", album="")
        before = self.destination.read_bytes()

        result = update_audio_file(self.session, changed, self.directory)

        self.assertEqual(result, "tagged")
        self.assertNotEqual(self.destination.read_bytes(), before)
        self.assertEqual(inspect_tags(self.destination).values["ARTIST"], ("New Composer",))
        self.assertEqual(inspect_tags(self.destination).source_sha1, self.legacy_sha1)
        self.session.get.assert_not_called()

    def test_different_remote_sha1_causes_exactly_one_verified_download(self):
        update_audio_file(self.session, self.audio, self.directory)
        original_managed = self.destination.read_bytes()
        remote = self.remote_variant()
        changed = replace(
            self.audio,
            url="https://oldschool.runescape.wiki/images/Track.ogg?version=2",
            expected_size=len(remote),
            remote_sha1=hashlib.sha1(remote).hexdigest(),
            title="Track (new metadata)",
        )
        self.use_remote_response(remote)

        result = update_audio_file(self.session, changed, self.directory)

        self.assertEqual(result, "updated")
        self.assertEqual(self.session.get.call_count, 1)
        self.assertNotEqual(self.destination.read_bytes(), original_managed)
        state = inspect_tags(self.destination)
        self.assertEqual(state.source_sha1, changed.remote_sha1)
        self.assertEqual(state.values["TITLE"], ("Track (new metadata)",))
        self.assertEqual(OggVorbis(self.destination).tags["X_REMOTE"], ["new remote version"])
        self.assertFalse((self.directory / "Track.ogg.part").exists())

    def test_missing_file_download_is_verified_and_tagged_before_rename(self):
        self.destination.unlink()
        self.use_remote_response(self.legacy_bytes)

        result = update_audio_file(self.session, self.audio, self.directory)

        self.assertEqual(result, "downloaded")
        self.assertEqual(self.session.get.call_count, 1)
        self.assertEqual(inspect_tags(self.destination).source_sha1, self.legacy_sha1)
        self.assertFalse((self.directory / "Track.ogg.part").exists())

    def test_download_size_failure_leaves_original_untouched(self):
        update_audio_file(self.session, self.audio, self.directory)
        original = self.destination.read_bytes()
        remote = self.remote_variant()
        changed = replace(
            self.audio,
            expected_size=len(remote) + 1,
            remote_sha1=hashlib.sha1(remote).hexdigest(),
        )
        self.use_remote_response(remote)

        with self.assertRaisesRegex(DownloadError, "has size"):
            update_audio_file(self.session, changed, self.directory)

        self.assertEqual(self.destination.read_bytes(), original)
        self.assertFalse((self.directory / "Track.ogg.part").exists())

    def test_download_sha1_failure_leaves_original_untouched(self):
        update_audio_file(self.session, self.audio, self.directory)
        original = self.destination.read_bytes()
        remote = self.remote_variant()
        changed = replace(
            self.audio,
            expected_size=len(remote),
            remote_sha1="0" * 40,
        )
        self.use_remote_response(remote)

        with self.assertRaisesRegex(DownloadError, "has SHA-1"):
            update_audio_file(self.session, changed, self.directory)

        self.assertEqual(self.destination.read_bytes(), original)
        self.assertFalse((self.directory / "Track.ogg.part").exists())

    def test_download_tagging_failure_preserves_original_and_cleans_part(self):
        update_audio_file(self.session, self.audio, self.directory)
        original = self.destination.read_bytes()
        remote = self.remote_variant()
        changed = replace(
            self.audio,
            expected_size=len(remote),
            remote_sha1=hashlib.sha1(remote).hexdigest(),
        )
        self.use_remote_response(remote)

        with patch(
            "audio_updater.write_tags_verified",
            side_effect=TaggingError("injected tag failure"),
        ):
            with self.assertRaisesRegex(TaggingError, "injected tag failure"):
                update_audio_file(self.session, changed, self.directory)

        self.assertEqual(self.destination.read_bytes(), original)
        self.assertFalse((self.directory / "Track.ogg.part").exists())

    def test_transfer_tag_and_promotion_are_distinct_ordered_steps(self):
        self.destination.unlink()
        temporary = self.directory / "Track.ogg.part"
        events = []

        def fake_download(*args, **kwargs):
            events.append("transfer")
            temporary.write_bytes(b"raw original bytes")
            return temporary

        def fake_tag(path, comments):
            events.append("tag")
            self.assertEqual(path, temporary)
            path.write_bytes(b"tagged temporary bytes")

        def fake_promote(path, destination):
            events.append("promote")
            path.replace(destination)

        with (
            patch(
                "audio_updater.download_to_temporary", side_effect=fake_download
            ),
            patch("audio_updater.write_tags_verified", side_effect=fake_tag),
            patch("audio_updater._promote_temporary", side_effect=fake_promote),
        ):
            result = update_audio_file(self.session, self.audio, self.directory)

        self.assertEqual(result, "downloaded")
        self.assertEqual(events, ["transfer", "tag", "promote"])
        self.assertEqual(self.destination.read_bytes(), b"tagged temporary bytes")
        self.assertFalse(temporary.exists())

    def test_promotion_failure_preserves_original_and_cleans_part(self):
        update_audio_file(self.session, self.audio, self.directory)
        original = self.destination.read_bytes()
        remote = self.remote_variant()
        changed = replace(
            self.audio,
            expected_size=len(remote),
            remote_sha1=hashlib.sha1(remote).hexdigest(),
        )
        self.use_remote_response(remote)

        with patch(
            "audio_updater._promote_temporary",
            side_effect=DownloadError("injected promotion failure"),
        ):
            with self.assertRaisesRegex(DownloadError, "injected promotion"):
                update_audio_file(self.session, changed, self.directory)

        self.assertEqual(self.destination.read_bytes(), original)
        self.assertFalse((self.directory / "Track.ogg.part").exists())

    def test_atomic_legacy_tagging_failure_preserves_original(self):
        original = self.destination.read_bytes()
        with patch(
            "audio_updater.atomic_tag_file",
            side_effect=TaggingError("injected atomic failure"),
        ):
            with self.assertRaisesRegex(TaggingError, "injected atomic failure"):
                update_audio_file(self.session, self.audio, self.directory)

        self.assertEqual(self.destination.read_bytes(), original)
        self.session.get.assert_not_called()


if __name__ == "__main__":
    unittest.main()
