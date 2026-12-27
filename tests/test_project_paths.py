import os
import unittest
from pathlib import Path
from unittest.mock import patch

from project_paths import (
    get_cache_dir,
    get_metadata_cache_path,
    get_musicbrainz_cache_path,
    get_ogg_urls_path,
    get_output_manifest_path,
)


class ProjectPathTests(unittest.TestCase):
    def test_uses_xdg_cache_home(self):
        cache_home = Path.cwd() / "xdg-cache"
        with patch.dict(os.environ, {"XDG_CACHE_HOME": str(cache_home)}):
            expected_dir = cache_home / "osrs-wiki-scraper"
            self.assertEqual(get_cache_dir(), expected_dir)
            self.assertEqual(
                get_ogg_urls_path(), expected_dir / "ogg_urls.txt"
            )
            self.assertEqual(
                get_metadata_cache_path(), expected_dir / "metadata.json"
            )
            self.assertEqual(
                get_musicbrainz_cache_path(), expected_dir / "musicbrainz.json"
            )

    def test_output_manifest_is_cached_per_resolved_output_directory(self):
        cache_home = Path.cwd() / "xdg-cache"
        with patch.dict(os.environ, {"XDG_CACHE_HOME": str(cache_home)}):
            first = get_output_manifest_path("output")
            same = get_output_manifest_path(Path.cwd() / "output")
            other = get_output_manifest_path("other")

        self.assertEqual(first, same)
        self.assertNotEqual(first, other)
        self.assertEqual(first.parent, cache_home / "osrs-wiki-scraper" / "output-manifests")
        self.assertEqual(first.suffix, ".json")
        self.assertEqual(len(first.stem), 64)

    def test_uses_home_cache_when_xdg_cache_home_is_unset(self):
        home = Path.cwd()
        with patch.dict(os.environ, {}, clear=True):
            with patch("project_paths.Path.home", return_value=home):
                self.assertEqual(
                    get_ogg_urls_path(),
                    home / ".cache" / "osrs-wiki-scraper" / "ogg_urls.txt",
                )

    def test_empty_xdg_cache_home_uses_home_cache(self):
        home = Path.cwd()
        with patch.dict(os.environ, {"XDG_CACHE_HOME": ""}):
            with patch("project_paths.Path.home", return_value=home):
                self.assertEqual(
                    get_cache_dir(), home / ".cache" / "osrs-wiki-scraper"
                )


if __name__ == "__main__":
    unittest.main()
