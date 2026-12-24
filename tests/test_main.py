import io
import subprocess
import sys
import unittest
from unittest.mock import patch

import main


class MainTests(unittest.TestCase):
    @patch("main.subprocess.run")
    def test_runs_scraper_then_downloader_with_output_argument(self, mock_run):
        main.main(["output"])

        self.assertEqual(
            [call.args[0] for call in mock_run.call_args_list],
            [
                [sys.executable, "scrape.py"],
                [
                    sys.executable,
                    "download.py",
                    "output",
                    "--download-delay",
                    "0.25",
                ],
            ],
        )
        for call in mock_run.call_args_list:
            self.assertTrue(call.kwargs["check"])

    @patch("main.subprocess.run")
    def test_forwards_refresh_and_download_delay(self, mock_run):
        main.main(["output", "--refresh", "--download-delay", "1.5"])

        self.assertEqual(
            [call.args[0] for call in mock_run.call_args_list],
            [
                [sys.executable, "scrape.py", "--refresh"],
                [
                    sys.executable,
                    "download.py",
                    "output",
                    "--download-delay",
                    "1.5",
                    "--refresh",
                ],
            ],
        )

    @patch("main.subprocess.run")
    def test_output_argument_is_required(self, mock_run):
        with patch("sys.stderr", new=io.StringIO()):
            with self.assertRaises(SystemExit) as raised:
                main.main([])

        self.assertEqual(raised.exception.code, 2)
        mock_run.assert_not_called()

    @patch("main.subprocess.run")
    def test_scraper_failure_prevents_downloader(self, mock_run):
        mock_run.side_effect = subprocess.CalledProcessError(1, "scrape.py")

        with self.assertRaises(subprocess.CalledProcessError):
            main.main(["output"])

        self.assertEqual(mock_run.call_count, 1)


if __name__ == "__main__":
    unittest.main()
