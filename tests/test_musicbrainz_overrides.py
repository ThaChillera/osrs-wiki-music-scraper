import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock

from audio_metadata import AudioFile, enrich_audio_files
from errors import DownloadError
from musicbrainz import ReleaseMatch, TrackPosition
from musicbrainz_overrides import SongOverride, load_overrides
from track_metadata import TrackLookup, TrackMetadata

OSC_ID = "de52defd-ba55-457b-ae69-08d295ec7f48"
COMBAT_ID = "de5be477-0c6e-42bd-8ee4-47c3a72ef744"
ALBUMS = (
    "RuneScape: Original Soundtrack Classics",
    "RuneScape: Old School Combat Classics",
)


def audio_record():
    return AudioFile(
        source_title="File:Dogs of War.ogg",
        page_title="File:Dogs of War.ogg",
        url="https://oldschool.runescape.wiki/images/Dogs_of_War.ogg",
        filename="Dogs_of_War.ogg",
        mime="application/ogg",
        expected_size=4,
        title="Dogs of War",
        remote_sha1="a" * 40,
    )


def track_metadata():
    return TrackMetadata(
        article_title="Dogs of War",
        file_title="File:Dogs of War.ogg",
        title="Dogs of War",
        artist="Ian Taylor",
        album="; ".join(ALBUMS),
        albums=ALBUMS,
    )


def position(number, disc=None):
    return TrackPosition(
        source_key="Dogs_of_War.ogg",
        medium_position=disc or 1,
        track_position=1,
        track_number=number,
        track_id="11111111-1111-4111-8111-111111111111",
        recording_id="22222222-2222-4222-8222-222222222222",
        disc_number=disc,
    )


def valid_payload():
    return {
        "version": 2,
        "assignments": [
            {
                "album": ALBUMS[0],
                "release_id": OSC_ID,
                "songs": ["Dogs_of_War.ogg"],
            },
            {
                "album": ALBUMS[1],
                "release_id": COMBAT_ID,
                "songs": ["Dogs_of_War.ogg"],
            },
        ],
    }


class OverrideFileTests(unittest.TestCase):
    def test_missing_file_and_valid_grouped_round_trip(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "overrides.json"
            self.assertEqual(load_overrides(path), {})
            path.write_text(json.dumps(valid_payload()), encoding="utf-8")

            loaded = load_overrides(path)

        self.assertEqual(
            loaded["Dogs_of_War.ogg"],
            SongOverride(albums=ALBUMS, release_ids=(OSC_ID, COMBAT_ID)),
        )

    def test_invalid_override_files_fail_closed(self):
        mutations = []
        wrong_uuid = copy.deepcopy(valid_payload())
        wrong_uuid["assignments"][0]["release_id"] = "not-a-uuid"
        mutations.append(wrong_uuid)
        unsafe_name = copy.deepcopy(valid_payload())
        unsafe_name["assignments"][0]["songs"] = ["../Dogs_of_War.ogg"]
        mutations.append(unsafe_name)
        duplicate_song = copy.deepcopy(valid_payload())
        duplicate_song["assignments"][0]["songs"] = [
            "Dogs_of_War.ogg",
            "Dogs_of_War.ogg",
        ]
        mutations.append(duplicate_song)
        duplicate_album = copy.deepcopy(valid_payload())
        duplicate_album["assignments"][1]["album"] = ALBUMS[0]
        mutations.append(duplicate_album)
        duplicate_ids = copy.deepcopy(valid_payload())
        duplicate_ids["assignments"][1]["release_id"] = OSC_ID
        mutations.append(duplicate_ids)
        duplicate_group = copy.deepcopy(valid_payload())
        duplicate_group["assignments"][1] = copy.deepcopy(
            duplicate_group["assignments"][0]
        )
        mutations.append(duplicate_group)
        wrong_version = copy.deepcopy(valid_payload())
        wrong_version["version"] = 99
        mutations.append(wrong_version)

        for payload in mutations:
            with self.subTest(payload=payload):
                with tempfile.TemporaryDirectory() as directory:
                    path = Path(directory) / "overrides.json"
                    path.write_text(json.dumps(payload), encoding="utf-8")
                    with self.assertRaises(DownloadError):
                        load_overrides(path)


class OverrideEnrichmentTests(unittest.TestCase):
    def test_manual_multi_release_assignment_precedes_automated_matching(self):
        filename = "Dogs_of_War.ogg"
        override = SongOverride(
            albums=ALBUMS,
            release_ids=(OSC_ID, COMBAT_ID),
        )
        resolver = MagicMock()
        lookup = TrackLookup(
            entries={"File:Dogs of War.ogg": track_metadata()}
        )

        records, warnings = enrich_audio_files(
            MagicMock(),
            [audio_record()],
            musicbrainz_resolver=resolver,
            track_lookup=lookup,
            overrides={filename: override},
        )

        resolver.resolve.assert_not_called()
        self.assertEqual(records[0].musicbrainz_albumid, OSC_ID)
        self.assertEqual(records[0].musicbrainz_albumids, (OSC_ID, COMBAT_ID))
        self.assertEqual(records[0].albums, ALBUMS)
        self.assertFalse(any("multiple explicit albums" in item for item in warnings))

    def test_release_id_order_follows_current_album_order(self):
        filename = "Dogs_of_War.ogg"
        override = SongOverride(
            albums=tuple(reversed(ALBUMS)),
            release_ids=(COMBAT_ID, OSC_ID),
        )
        lookup = TrackLookup(
            entries={"File:Dogs of War.ogg": track_metadata()}
        )

        records, _ = enrich_audio_files(
            MagicMock(),
            [audio_record()],
            musicbrainz_resolver=MagicMock(),
            track_lookup=lookup,
            overrides={filename: override},
        )

        self.assertEqual(records[0].musicbrainz_albumid, OSC_ID)
        self.assertEqual(records[0].musicbrainz_albumids, (OSC_ID, COMBAT_ID))

    def test_manual_lookup_adds_positions_in_wiki_album_order(self):
        override = SongOverride(
            albums=ALBUMS,
            release_ids=(OSC_ID, COMBAT_ID),
        )
        resolver = MagicMock()

        def lookup(release_id, identities):
            self.assertEqual(
                [item.source_key for item in identities], ["Dogs_of_War.ogg"]
            )
            if release_id == OSC_ID:
                return ReleaseMatch(
                    status="matched",
                    release_id=release_id,
                    positions=(position("4"),),
                )
            return ReleaseMatch(
                status="matched",
                release_id=release_id,
                positions=(position("9", 2),),
            )

        resolver.lookup_release.side_effect = lookup
        lookup_metadata = TrackLookup(
            entries={"File:Dogs of War.ogg": track_metadata()}
        )
        records, warnings = enrich_audio_files(
            MagicMock(),
            [audio_record()],
            musicbrainz_resolver=resolver,
            track_lookup=lookup_metadata,
            overrides={"Dogs_of_War.ogg": override},
        )

        resolver.resolve.assert_not_called()
        self.assertEqual(resolver.lookup_release.call_count, 2)
        self.assertEqual(records[0].track_numbers, ("4", "9"))
        self.assertEqual(records[0].disc_numbers, ("", "2"))
        self.assertEqual(warnings, [])

    def test_manual_lookup_failure_retains_reviewed_id_but_not_a_number(self):
        override = SongOverride(albums=ALBUMS, release_ids=(OSC_ID, COMBAT_ID))
        resolver = MagicMock()
        resolver.lookup_release.return_value = ReleaseMatch(
            status="error", detail="detail unavailable"
        )
        lookup_metadata = TrackLookup(
            entries={"File:Dogs of War.ogg": track_metadata()}
        )

        records, warnings = enrich_audio_files(
            MagicMock(),
            [audio_record()],
            musicbrainz_resolver=resolver,
            track_lookup=lookup_metadata,
            overrides={"Dogs_of_War.ogg": override},
        )

        self.assertEqual(records[0].musicbrainz_albumids, (OSC_ID, COMBAT_ID))
        self.assertEqual(records[0].track_numbers, ("", ""))
        self.assertEqual(records[0].disc_numbers, ("", ""))
        self.assertEqual(
            sum("TRACKNUMBER left unset" in item for item in warnings), 2
        )

    def test_stale_override_albums_are_rejected(self):
        filename = "Dogs_of_War.ogg"
        override = SongOverride(
            albums=("Wrong Album",),
            release_ids=(OSC_ID,),
        )
        lookup = TrackLookup(
            entries={"File:Dogs of War.ogg": track_metadata()}
        )

        with self.assertRaisesRegex(DownloadError, "does not match current albums"):
            enrich_audio_files(
                MagicMock(),
                [audio_record()],
                musicbrainz_resolver=MagicMock(),
                track_lookup=lookup,
                overrides={filename: override},
            )


if __name__ == "__main__":
    unittest.main()
