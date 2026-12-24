import io
import tempfile
import unittest
from dataclasses import replace
from unittest.mock import MagicMock, patch

import download
from audio_metadata import AudioFile


class DownloadOrchestrationTests(unittest.TestCase):
    def setUp(self):
        stdout = patch("sys.stdout", new=io.StringIO())
        stdout.start()
        self.addCleanup(stdout.stop)
        self.titles = ["File:Track.ogg"]
        self.record = AudioFile(
            source_title="File:Track.ogg",
            page_title="File:Track.ogg",
            url="https://oldschool.runescape.wiki/images/Track.ogg",
            filename="Track.ogg",
            mime="application/ogg",
            expected_size=4,
        )

    def test_fresh_metadata_cache_avoids_resolution(self):
        with tempfile.TemporaryDirectory() as directory:
            with (
                patch("download.read_file_titles", return_value=self.titles),
                patch("download.load_metadata_cache", return_value=[self.record]),
                patch("download.resolve_audio_files") as resolve,
                patch("download.save_metadata_cache") as save,
                patch("download.download_file", return_value="skipped") as transfer,
                patch("download.RequestPacer") as pacer_class,
            ):
                result = download.download_all(MagicMock(), directory)

        self.assertEqual(result, (0, 1))
        resolve.assert_not_called()
        save.assert_not_called()
        pacer_class.assert_called_once_with(download.DEFAULT_DOWNLOAD_DELAY)
        self.assertIs(
            transfer.call_args.kwargs["pacer"], pacer_class.return_value
        )

    def test_alias_records_are_deduplicated_for_transfer(self):
        alias = replace(self.record, source_title="File:Alias.ogg")
        with tempfile.TemporaryDirectory() as directory:
            with (
                patch(
                    "download.read_file_titles",
                    return_value=[self.record.source_title, alias.source_title],
                ),
                patch(
                    "download.load_metadata_cache",
                    return_value=[self.record, alias],
                ),
                patch("download.download_file", return_value="skipped") as transfer,
                patch("download.RequestPacer"),
            ):
                result = download.download_all(MagicMock(), directory)

        self.assertEqual(result, (0, 1))
        self.assertEqual(transfer.call_count, 1)

    def test_cache_miss_resolves_and_saves_metadata(self):
        with tempfile.TemporaryDirectory() as directory:
            with (
                patch("download.read_file_titles", return_value=self.titles),
                patch("download.load_metadata_cache", return_value=None),
                patch(
                    "download.resolve_audio_files", return_value=[self.record]
                ) as resolve,
                patch("download.save_metadata_cache") as save,
                patch("download.download_file", return_value="skipped"),
                patch("download.RequestPacer"),
            ):
                download.download_all(MagicMock(), directory)

        resolve.assert_called_once()
        save.assert_called_once_with([self.record], self.titles)

    def test_refresh_bypasses_metadata_cache(self):
        with tempfile.TemporaryDirectory() as directory:
            with (
                patch("download.read_file_titles", return_value=self.titles),
                patch("download.load_metadata_cache") as load,
                patch(
                    "download.resolve_audio_files", return_value=[self.record]
                ),
                patch("download.save_metadata_cache"),
                patch("download.download_file", return_value="skipped"),
                patch("download.RequestPacer"),
            ):
                download.download_all(MagicMock(), directory, refresh=True)

        load.assert_not_called()


if __name__ == "__main__":
    unittest.main()
