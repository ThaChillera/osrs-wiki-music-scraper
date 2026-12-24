import subprocess
import sys
import unittest
from unittest.mock import patch

import main


class MainTests(unittest.TestCase):
    @patch("main.subprocess.run")
    def test_runs_scraper_then_downloader_with_current_python(self, mock_run):
        main.main()
        self.assertEqual(
            [call.args[0] for call in mock_run.call_args_list],
            [[sys.executable, "scrape.py"], [sys.executable, "download.py"]],
        )
        for call in mock_run.call_args_list:
            self.assertTrue(call.kwargs["check"])

    @patch("main.subprocess.run")
    def test_scraper_failure_prevents_downloader(self, mock_run):
        mock_run.side_effect = subprocess.CalledProcessError(1, "scrape.py")

        with self.assertRaises(subprocess.CalledProcessError):
            main.main()

        self.assertEqual(mock_run.call_count, 1)


if __name__ == "__main__":
    unittest.main()
