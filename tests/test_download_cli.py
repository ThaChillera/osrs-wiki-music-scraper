import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import download
from audio_downloader import DEFAULT_DOWNLOAD_DELAY


class DownloadCliTests(unittest.TestCase):
    @patch("download.create_session")
    def test_output_argument_is_required(self, mock_create_session):
        with patch("sys.stderr", new=io.StringIO()):
            with self.assertRaises(SystemExit) as raised:
                download.main([])

        self.assertEqual(raised.exception.code, 2)
        mock_create_session.assert_not_called()

    def test_output_argument_is_passed_to_download_all(self):
        session = MagicMock()
        session.__enter__.return_value = session

        with patch("download.create_session", return_value=session):
            with patch("download.download_all") as mock_download_all:
                download.main(["output"])

        mock_download_all.assert_called_once_with(
            session,
            Path("output"),
            refresh=False,
            download_delay=DEFAULT_DOWNLOAD_DELAY,
            audio_session=session,
        )

    def test_refresh_and_delay_options_are_forwarded(self):
        session = MagicMock()
        session.__enter__.return_value = session

        with patch("download.create_session", return_value=session):
            with patch("download.download_all") as mock_download_all:
                download.main(
                    ["output", "--refresh", "--download-delay", "1.5"]
                )

        mock_download_all.assert_called_once_with(
            session,
            Path("output"),
            refresh=True,
            download_delay=1.5,
            audio_session=session,
        )

    def test_reads_scrape_output_from_xdg_cache(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.dict(os.environ, {"XDG_CACHE_HOME": directory}):
                path = (
                    Path(directory)
                    / "osrs-wiki-scraper"
                    / "ogg_urls.txt"
                )
                path.parent.mkdir(parents=True)
                path.write_text(
                    "# osrs-wiki-scraper_v1 count=2\n"
                    "/w/File:Alpha.ogg\n/w/File:Beta_Gamma.ogg\n",
                    encoding="utf-8",
                )

                self.assertEqual(
                    download.read_file_titles(),
                    ["File:Alpha.ogg", "File:Beta Gamma.ogg"],
                )


if __name__ == "__main__":
    unittest.main()
