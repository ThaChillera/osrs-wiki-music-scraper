import json
import tempfile
import unittest
from pathlib import Path

from audio_metadata import (
    AudioFile,
    load_metadata_cache,
    save_metadata_cache,
)
from cache import CACHE_TTL_SECONDS


class MetadataCacheTests(unittest.TestCase):
    def setUp(self):
        self.titles = ["File:Track.ogg"]
        self.record = AudioFile(
            source_title="File:Track.ogg",
            page_title="File:Track.ogg",
            url="https://oldschool.runescape.wiki/images/Track.ogg?version",
            filename="Track.ogg",
            mime="application/ogg",
            expected_size=4,
        )

    def test_round_trip(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "metadata.json"
            save_metadata_cache([self.record], self.titles, path)
            self.assertEqual(load_metadata_cache(self.titles, path), [self.record])

    def test_cache_expires_after_twenty_three_hours_and_thirty_minutes(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "metadata.json"
            save_metadata_cache([self.record], self.titles, path)
            modified = path.stat().st_mtime
            self.assertIsNone(
                load_metadata_cache(
                    self.titles, path, now=modified + CACHE_TTL_SECONDS
                )
            )

    def test_different_scrape_titles_are_a_cache_miss(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "metadata.json"
            save_metadata_cache([self.record], self.titles, path)
            self.assertIsNone(load_metadata_cache(["File:Other.ogg"], path))

    def test_incomplete_record_subset_is_a_miss(self):
        other = AudioFile(
            source_title="File:Other.ogg",
            page_title="File:Other.ogg",
            url="https://oldschool.runescape.wiki/images/Other.ogg",
            filename="Other.ogg",
            mime="application/ogg",
            expected_size=4,
        )
        titles = [self.record.source_title, other.source_title]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "metadata.json"
            save_metadata_cache([self.record, other], titles, path)
            payload = json.loads(path.read_text(encoding="utf-8"))
            payload["files"] = payload["files"][:1]
            path.write_text(json.dumps(payload), encoding="utf-8")

            self.assertIsNone(load_metadata_cache(titles, path))

    def test_alias_records_round_trip_without_losing_titles(self):
        alias = AudioFile(
            source_title="File:Alias.ogg",
            page_title=self.record.page_title,
            url=self.record.url,
            filename=self.record.filename,
            mime=self.record.mime,
            expected_size=self.record.expected_size,
        )
        titles = [self.record.source_title, alias.source_title]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "metadata.json"
            save_metadata_cache([self.record, alias], titles, path)
            self.assertEqual(
                load_metadata_cache(titles, path), [self.record, alias]
            )

    def test_malformed_cache_is_a_miss(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "metadata.json"
            path.write_text("{broken", encoding="utf-8")
            self.assertIsNone(load_metadata_cache(self.titles, path))


if __name__ == "__main__":
    unittest.main()
