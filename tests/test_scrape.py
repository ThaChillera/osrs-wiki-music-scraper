import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import scrape
from cache import CACHE_TTL_SECONDS


class ScrapeTests(unittest.TestCase):
    @patch("scrape.get_json")
    def test_extracts_only_unique_ogg_file_links(self, mock_get_json):
        mock_get_json.return_value = {
            "parse": {
                "links": [
                    {"ns": 0, "title": "File:Not-a-file-link.ogg"},
                    {"ns": 6, "title": "File:Alpha.ogg"},
                    {"ns": 6, "*": "File:Beta_Gamma.ogg"},
                    {"ns": 6, "title": "File:Alpha.ogg"},
                    {"ns": 6, "title": "File:All's Fairy.ogg"},
                    {"ns": 6, "title": "File:Ignore.OGG"},
                    {"ns": 6, "title": "File:Ignore.txt"},
                ]
            }
        }

        urls = scrape.get_ogg_urls(object())

        self.assertEqual(
            urls,
            [
                "/w/File:Alpha.ogg",
                "/w/File:Beta_Gamma.ogg",
                "/w/File:All%27s_Fairy.ogg",
            ],
        )
        params = mock_get_json.call_args.args[1]
        self.assertEqual(params["action"], "parse")
        self.assertEqual(params["page"], "Music")
        self.assertEqual(params["prop"], "links")

    @patch("scrape.get_json")
    def test_malformed_parse_response_fails(self, mock_get_json):
        mock_get_json.return_value = {"parse": {}}
        with self.assertRaises(scrape.WikiClientError):
            scrape.get_ogg_urls(object())

    def test_save_urls_to_file_replaces_content(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "ogg_urls.txt"
            path.write_text("old content\n", encoding="utf-8")

            scrape.save_urls_to_file(["/w/File:A.ogg", "/w/File:B.ogg"], path)

            self.assertEqual(
                path.read_text(encoding="utf-8"),
                f"{scrape.CACHE_HEADER_PREFIX}2\n"
                "/w/File:A.ogg\n/w/File:B.ogg\n",
            )
            self.assertEqual(list(Path(directory).glob("*.tmp")), [])

    def test_default_output_uses_xdg_cache(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.dict(os.environ, {"XDG_CACHE_HOME": directory}):
                scrape.save_urls_to_file(["/w/File:Alpha.ogg"])

                path = (
                    Path(directory)
                    / "osrs-wiki-scraper"
                    / "ogg_urls.txt"
                )
                self.assertEqual(
                    path.read_text(encoding="utf-8"),
                    f"{scrape.CACHE_HEADER_PREFIX}1\n/w/File:Alpha.ogg\n"
                )

    def test_cached_urls_expire_after_twenty_three_hours_and_thirty_minutes(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "ogg_urls.txt"
            scrape.save_urls_to_file(["/w/File:Alpha.ogg"], path)
            modified = path.stat().st_mtime

            self.assertEqual(
                scrape.load_cached_urls(
                    path, now=modified + CACHE_TTL_SECONDS - 1
                ),
                ["/w/File:Alpha.ogg"],
            )
            self.assertIsNone(
                scrape.load_cached_urls(path, now=modified + CACHE_TTL_SECONDS)
            )

    def test_truncated_or_invalid_cache_is_a_miss(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "ogg_urls.txt"
            path.write_text(
                f"{scrape.CACHE_HEADER_PREFIX}2\n/w/File:Alpha.ogg\n",
                encoding="utf-8",
            )
            self.assertIsNone(scrape.load_cached_urls(path))

            path.write_text(
                f"{scrape.CACHE_HEADER_PREFIX}1\nnot-a-wiki-file-url\n",
                encoding="utf-8",
            )
            self.assertIsNone(scrape.load_cached_urls(path))

    def test_main_uses_fresh_cache_without_opening_session(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.dict(os.environ, {"XDG_CACHE_HOME": directory}):
                scrape.save_urls_to_file(["/w/File:Alpha.ogg"])
                with patch("scrape.create_session") as create_session:
                    with patch("sys.stdout", new=io.StringIO()):
                        scrape.main([])

                create_session.assert_not_called()

    def test_refresh_replaces_fresh_cache(self):
        session = MagicMock()
        session.__enter__.return_value = session
        with tempfile.TemporaryDirectory() as directory:
            with patch.dict(os.environ, {"XDG_CACHE_HOME": directory}):
                scrape.save_urls_to_file(["/w/File:Old.ogg"])
                with patch("scrape.create_session", return_value=session):
                    with patch(
                        "scrape.get_ogg_urls",
                        return_value=["/w/File:New.ogg"],
                    ) as get_ogg_urls:
                        with patch("sys.stdout", new=io.StringIO()):
                            scrape.main(["--refresh"])

                get_ogg_urls.assert_called_once_with(session)
                path = (
                    Path(directory)
                    / "osrs-wiki-scraper"
                    / "ogg_urls.txt"
                )
                self.assertEqual(
                    path.read_text(encoding="utf-8"),
                    f"{scrape.CACHE_HEADER_PREFIX}1\n/w/File:New.ogg\n"
                )


if __name__ == "__main__":
    unittest.main()
