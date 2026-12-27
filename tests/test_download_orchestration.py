import io
import tempfile
import unittest
from dataclasses import replace
from unittest.mock import MagicMock, patch

import download
from audio_metadata import AudioFile
from errors import DownloadError


class DownloadOrchestrationTests(unittest.TestCase):
    def setUp(self):
        stdout = patch("sys.stdout", new=io.StringIO())
        stdout.start()
        self.addCleanup(stdout.stop)
        self.stderr = io.StringIO()
        stderr = patch("sys.stderr", new=self.stderr)
        stderr.start()
        self.addCleanup(stderr.stop)
        self.titles = ["File:Track.ogg"]
        self.record = AudioFile(
            source_title="File:Track.ogg",
            page_title="File:Track.ogg",
            url="https://oldschool.runescape.wiki/images/Track.ogg",
            filename="Track.ogg",
            mime="application/ogg",
            expected_size=4,
            title="Track",
            artist="Composer",
            remote_sha1="a" * 40,
        )

    def output_patches(self, update):
        return (
            patch("download.update_album_files", update),
            patch("download.cleanup_stale_destinations", return_value=0),
            patch("download.write_playlist", return_value=1),
            patch("download.write_manifest", return_value=1),
        )

    def test_fresh_metadata_cache_avoids_resolution(self):
        with tempfile.TemporaryDirectory() as directory:
            update = MagicMock(return_value=("skipped",))
            patches = self.output_patches(update)
            with (
                patch("download.read_file_titles", return_value=self.titles),
                patch("download.load_metadata_cache", return_value=[self.record]),
                patch("download.resolve_audio_files") as resolve,
                patch("download.enrich_audio_files") as enrich,
                patch("download.save_metadata_cache") as save,
                patch("download.RequestPacer") as pacer_class,
                patches[0],
                patches[1],
                patches[2],
                patches[3],
            ):
                result = download.download_all(MagicMock(), directory)

        self.assertEqual(result, download.UpdateSummary(skipped=1))
        resolve.assert_not_called()
        enrich.assert_not_called()
        save.assert_not_called()
        pacer_class.assert_called_once_with(download.DEFAULT_DOWNLOAD_DELAY)
        self.assertIs(update.call_args.kwargs["pacer"], pacer_class.return_value)
        self.assertIn("Metadata gaps", self.stderr.getvalue())
        self.assertIn("without an explicit ALBUM", self.stderr.getvalue())

    def test_alias_records_are_deduplicated_for_transfer(self):
        alias = replace(self.record, source_title="File:Alias.ogg")
        with tempfile.TemporaryDirectory() as directory:
            update = MagicMock(return_value=("skipped",))
            patches = self.output_patches(update)
            with (
                patch(
                    "download.read_file_titles",
                    return_value=[self.record.source_title, alias.source_title],
                ),
                patch(
                    "download.load_metadata_cache",
                    return_value=[self.record, alias],
                ),
                patch("download.RequestPacer"),
                patches[0],
                patches[1],
                patches[2],
                patches[3],
            ):
                result = download.download_all(MagicMock(), directory)

        self.assertEqual(result, download.UpdateSummary(skipped=1))
        self.assertEqual(update.call_count, 1)

    def test_cache_miss_resolves_enriches_and_saves_metadata(self):
        with tempfile.TemporaryDirectory() as directory:
            patches = self.output_patches(MagicMock(return_value=("skipped",)))
            with (
                patch("download.read_file_titles", return_value=self.titles),
                patch("download.load_metadata_cache", return_value=None),
                patch(
                    "download.resolve_audio_files", return_value=[self.record]
                ) as resolve,
                patch(
                    "download.enrich_audio_files", return_value=([self.record], [])
                ) as enrich,
                patch("download.save_metadata_cache") as save,
                patch("download.RequestPacer"),
                patches[0],
                patches[1],
                patches[2],
                patches[3],
            ):
                download.download_all(MagicMock(), directory)

        resolve.assert_called_once()
        enrich.assert_called_once()
        save.assert_called_once_with([self.record], self.titles)

    def test_refresh_bypasses_metadata_cache(self):
        with tempfile.TemporaryDirectory() as directory:
            patches = self.output_patches(MagicMock(return_value=("skipped",)))
            with (
                patch("download.read_file_titles", return_value=self.titles),
                patch("download.load_metadata_cache") as load,
                patch(
                    "download.resolve_audio_files", return_value=[self.record]
                ),
                patch(
                    "download.enrich_audio_files", return_value=([self.record], [])
                ),
                patch("download.save_metadata_cache"),
                patch("download.RequestPacer"),
                patches[0],
                patches[1],
                patches[2],
                patches[3],
            ):
                download.download_all(MagicMock(), directory, refresh=True)

        load.assert_not_called()

    def test_update_failure_produces_nonzero_error_and_skips_finalizers(self):
        with tempfile.TemporaryDirectory() as directory:
            with (
                patch("download.read_file_titles", return_value=self.titles),
                patch("download.load_metadata_cache", return_value=[self.record]),
                patch("download.RequestPacer"),
                patch(
                    "download.update_album_files",
                    side_effect=DownloadError("legacy conflict"),
                ),
                patch("download.cleanup_stale_destinations") as cleanup,
                patch("download.write_playlist") as playlist,
                patch("download.write_manifest") as manifest,
            ):
                with self.assertRaisesRegex(DownloadError, "1 file update"):
                    download.download_all(MagicMock(), directory)

            cleanup.assert_not_called()
            playlist.assert_not_called()
            manifest.assert_not_called()


if __name__ == "__main__":
    unittest.main()
