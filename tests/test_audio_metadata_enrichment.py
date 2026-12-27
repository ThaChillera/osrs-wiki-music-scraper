import unittest
from dataclasses import replace
from unittest.mock import MagicMock, patch

from audio_metadata import AudioFile, enrich_audio_files
from musicbrainz import ReleaseMatch, TrackPosition
from track_metadata import TrackLookup, TrackMetadata

RELEASE_ID = "9b740e16-e7cc-44f0-bd8c-f87dd744641b"
TRACK_ID = "11111111-1111-4111-8111-111111111111"
RECORDING_ID = "22222222-2222-4222-8222-222222222222"


def position(source_key, number, disc=None):
    return TrackPosition(
        source_key=source_key,
        medium_position=disc or 1,
        track_position=1,
        track_number=number,
        track_id=TRACK_ID,
        recording_id=RECORDING_ID,
        disc_number=disc,
    )


def audio(filename="Track.ogg", source=None, page=None):
    return AudioFile(
        source_title=source or f"File:{filename}",
        page_title=page or f"File:{filename}",
        url=f"https://oldschool.runescape.wiki/images/{filename}",
        filename=filename,
        mime="application/ogg",
        expected_size=4,
        title=filename[:-4].replace("_", " "),
        remote_sha1="a" * 40,
    )


def track(article="Article", file="File:Track.ogg", title="Track", album="Album"):
    return TrackMetadata(
        article_title=article,
        file_title=file,
        title=title,
        artist="Composer One; Composer Two",
        album=album,
        albums=(album,) if album else (),
    )


class EnrichAudioFilesTests(unittest.TestCase):
    def resolve(self, records, lookup, resolver=None, include_musicbrainz=False):
        with patch("track_metadata.build_track_lookup", return_value=lookup):
            return enrich_audio_files(
                MagicMock(),
                records,
                include_musicbrainz=include_musicbrainz,
                musicbrainz_resolver=resolver,
            )

    def test_track_fields_are_applied_and_missing_album_is_silent(self):
        lookup = TrackLookup(
            entries={"File:Track.ogg": track(album="")}
        )
        records, warnings = self.resolve([audio()], lookup)

        self.assertEqual(records[0].title, "Track")
        self.assertEqual(records[0].artist, "Composer One; Composer Two")
        self.assertEqual(records[0].album, "")
        self.assertEqual(records[0].musicbrainz_albumid, "")
        self.assertEqual(warnings, [])

    def test_missing_track_uses_only_cleaned_file_title_fallback(self):
        records, warnings = self.resolve([audio("Unknown_Track.ogg")], TrackLookup())

        self.assertEqual(records[0].title, "Unknown Track")
        self.assertEqual(records[0].artist, "")
        self.assertEqual(records[0].album, "")
        self.assertTrue(any("no unambiguous track article" in item for item in warnings))

    def test_file_redirect_source_and_page_are_checked_as_aliases(self):
        record = audio(
            source="File:Old name.ogg",
            page="File:Canonical name.ogg",
        )
        lookup = TrackLookup(
            entries={
                "File:Canonical name.ogg": track(
                    file="File:Canonical name.ogg", title="Canonical"
                )
            }
        )
        records, _ = self.resolve([record], lookup)
        self.assertEqual(records[0].title, "Canonical")

    def test_ambiguous_canonical_page_does_not_fall_back_to_source_entry(self):
        record = audio(source="File:Alias.ogg", page="File:Shared.ogg")
        lookup = TrackLookup(
            entries={"File:Alias.ogg": track(file="File:Alias.ogg")},
            ambiguous={"File:Shared.ogg": ("Article A", "Article B")},
        )
        records, warnings = self.resolve([record], lookup)
        self.assertEqual(records[0].artist, "")
        self.assertTrue(any("ambiguous" in warning for warning in warnings))

    def test_musicbrainz_is_resolved_once_per_album(self):
        first = audio("One.ogg")
        second = audio("Two.ogg")
        no_album = audio("Three.ogg")
        lookup = TrackLookup(
            entries={
                "File:One.ogg": track(file="File:One.ogg", title="One"),
                "File:Two.ogg": track(file="File:Two.ogg", title="Two"),
                "File:Three.ogg": track(file="File:Three.ogg", title="Three", album=""),
            }
        )
        resolver = MagicMock()
        resolver.resolve.return_value = ReleaseMatch(
            status="matched", release_id=RELEASE_ID
        )

        records, _ = self.resolve(
            [first, second, no_album],
            lookup,
            resolver=resolver,
            include_musicbrainz=True,
        )

        self.assertEqual(resolver.resolve.call_count, 1)
        identities = resolver.resolve.call_args.args[1]
        self.assertEqual({item.title for item in identities}, {"One", "Two"})
        self.assertEqual(records[0].musicbrainz_albumid, RELEASE_ID)
        self.assertEqual(records[0].musicbrainz_albumids, (RELEASE_ID,))
        self.assertEqual(records[1].musicbrainz_albumid, RELEASE_ID)
        self.assertEqual(records[1].musicbrainz_albumids, (RELEASE_ID,))
        self.assertEqual(records[2].musicbrainz_albumid, "")
        self.assertEqual(records[2].musicbrainz_albumids, ())

    def test_multiple_albums_are_preserved_but_require_manual_resolution(self):
        metadata = replace(
            track(),
            album="Album One; Album Two",
            albums=("Album One", "Album Two"),
        )
        lookup = TrackLookup(entries={"File:Track.ogg": metadata})
        resolver = MagicMock()

        records, warnings = self.resolve(
            [audio()], lookup, resolver=resolver, include_musicbrainz=True
        )

        resolver.resolve.assert_not_called()
        self.assertEqual(records[0].albums, ("Album One", "Album Two"))
        self.assertEqual(records[0].album, "Album One; Album Two")
        self.assertEqual(records[0].musicbrainz_albumid, "")
        self.assertTrue(any("multiple explicit albums" in item for item in warnings))

    def test_uncertain_musicbrainz_result_leaves_id_empty_and_reports(self):
        lookup = TrackLookup(entries={"File:Track.ogg": track()})
        resolver = MagicMock()
        resolver.resolve.return_value = ReleaseMatch(
            status="ambiguous", detail="two releases remain plausible"
        )
        records, warnings = self.resolve(
            [audio()], lookup, resolver=resolver, include_musicbrainz=True
        )

        self.assertEqual(records[0].musicbrainz_albumid, "")
        self.assertTrue(any("two releases remain plausible" in item for item in warnings))

    def test_unique_positions_are_mapped_by_source_key(self):
        lookup = TrackLookup(
            entries={
                "File:One.ogg": track(file="File:One.ogg", title="One"),
                "File:Two.ogg": track(file="File:Two.ogg", title="Two"),
            }
        )
        resolver = MagicMock()
        resolver.resolve.return_value = ReleaseMatch(
            status="matched",
            release_id=RELEASE_ID,
            positions=(position("Two.ogg", "8", 2), position("One.ogg", "3")),
        )

        records, warnings = self.resolve(
            [audio("One.ogg"), audio("Two.ogg")],
            lookup,
            resolver=resolver,
            include_musicbrainz=True,
        )

        identities = resolver.resolve.call_args.args[1]
        self.assertEqual(
            {item.source_key for item in identities}, {"One.ogg", "Two.ogg"}
        )
        self.assertEqual(records[0].track_numbers, ("3",))
        self.assertEqual(records[0].disc_numbers, ("",))
        self.assertEqual(records[1].track_numbers, ("8",))
        self.assertEqual(records[1].disc_numbers, ("2",))
        self.assertEqual(warnings, [])

    def test_ambiguous_position_keeps_release_but_leaves_number_unset(self):
        lookup = TrackLookup(entries={"File:Track.ogg": track()})
        resolver = MagicMock()
        resolver.resolve.return_value = ReleaseMatch(
            status="matched",
            release_id=RELEASE_ID,
            detail="title matching was not one-to-one",
        )

        records, warnings = self.resolve(
            [audio()], lookup, resolver=resolver, include_musicbrainz=True
        )

        self.assertEqual(records[0].musicbrainz_albumids, (RELEASE_ID,))
        self.assertEqual(records[0].track_numbers, ("",))
        self.assertEqual(records[0].disc_numbers, ("",))
        self.assertTrue(any("TRACKNUMBER left unset" in item for item in warnings))
        self.assertTrue(any("not one-to-one" in item for item in warnings))

    def test_alias_metadata_conflicts_are_not_silently_applied(self):
        first = audio(source="File:One.ogg", page="File:Shared.ogg")
        lookup = TrackLookup(
            entries={
                "File:One.ogg": track(article="One", file="File:One.ogg", title="One"),
                "File:Two.ogg": track(article="Two", file="File:Two.ogg", title="Two"),
                "File:Shared.ogg": track(article="Shared", file="File:Shared.ogg"),
            }
        )
        # The canonical match plus a conflicting source match is unsafe.
        records, warnings = self.resolve([first], lookup)
        self.assertEqual(records[0].artist, "")
        self.assertTrue(any("Conflicting track articles" in item for item in warnings))


if __name__ == "__main__":
    unittest.main()
