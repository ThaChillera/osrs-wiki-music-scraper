import os
import unittest
from pathlib import Path
from unittest.mock import patch

from project_paths import (
    get_cache_dir,
    get_metadata_cache_path,
    get_ogg_urls_path,
)


class ProjectPathTests(unittest.TestCase):
    def test_uses_xdg_cache_home(self):
        with patch.dict(os.environ, {"XDG_CACHE_HOME": "/xdg/cache"}):
            self.assertEqual(
                get_cache_dir(), Path("/xdg/cache/osrs-wiki-scraper")
            )
            self.assertEqual(
                get_ogg_urls_path(),
                Path("/xdg/cache/osrs-wiki-scraper/ogg_urls.txt"),
            )
            self.assertEqual(
                get_metadata_cache_path(),
                Path("/xdg/cache/osrs-wiki-scraper/metadata.json"),
            )

    def test_uses_home_cache_when_xdg_cache_home_is_unset(self):
        with patch.dict(os.environ, {}, clear=True):
            with patch(
                "project_paths.Path.home", return_value=Path("/home/alice")
            ):
                self.assertEqual(
                    get_ogg_urls_path(),
                    Path("/home/alice/.cache/osrs-wiki-scraper/ogg_urls.txt"),
                )

    def test_empty_xdg_cache_home_uses_home_cache(self):
        with patch.dict(os.environ, {"XDG_CACHE_HOME": ""}):
            with patch(
                "project_paths.Path.home", return_value=Path("/home/alice")
            ):
                self.assertEqual(
                    get_cache_dir(), Path("/home/alice/.cache/osrs-wiki-scraper")
                )


if __name__ == "__main__":
    unittest.main()
