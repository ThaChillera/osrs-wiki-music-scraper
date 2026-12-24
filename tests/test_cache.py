import tempfile
import unittest
from pathlib import Path

from cache import (
    CACHE_TTL_SECONDS,
    atomic_write_json,
    is_cache_fresh,
    read_json_if_fresh,
    read_text_if_fresh,
)


class CacheTests(unittest.TestCase):
    def test_ttl_is_twenty_three_hours_and_thirty_minutes(self):
        self.assertEqual(CACHE_TTL_SECONDS, 84_600)

    def test_cache_expires_after_exactly_twenty_three_hours_and_thirty_minutes(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "cache.txt"
            path.write_text("cached\n", encoding="utf-8")
            modified = path.stat().st_mtime

            self.assertTrue(is_cache_fresh(path, modified + CACHE_TTL_SECONDS - 1))
            self.assertFalse(is_cache_fresh(path, modified + CACHE_TTL_SECONDS))
            self.assertEqual(
                read_text_if_fresh(path, modified + CACHE_TTL_SECONDS - 1),
                "cached\n",
            )
            self.assertIsNone(
                read_text_if_fresh(path, modified + CACHE_TTL_SECONDS)
            )

    def test_future_mtime_is_not_accepted_as_fresh(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "cache.txt"
            path.write_text("cached", encoding="utf-8")
            modified = path.stat().st_mtime
            self.assertFalse(is_cache_fresh(path, modified - 1))

    def test_malformed_json_is_a_cache_miss(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "metadata.json"
            path.write_text("{not json", encoding="utf-8")
            self.assertIsNone(read_json_if_fresh(path))

    def test_invalid_utf8_is_a_cache_miss(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "metadata.json"
            path.write_bytes(b"\xff\xfe\x00")
            self.assertIsNone(read_text_if_fresh(path))
            self.assertIsNone(read_json_if_fresh(path))

    def test_atomic_json_write_replaces_content(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "nested" / "metadata.json"
            atomic_write_json(path, {"version": 1})
            atomic_write_json(path, {"version": 2})
            self.assertEqual(read_json_if_fresh(path), {"version": 2})
            self.assertEqual(list(path.parent.glob("*.tmp")), [])


if __name__ == "__main__":
    unittest.main()
