import unittest
from unittest.mock import patch

from track_metadata import (
    TrackLookup,
    TrackMetadata,
    build_track_lookup,
    canonical_file_title,
    get_track_metadata,
    parse_infobox_music,
)
from http_client import HttpClientError


def infobox(name="Song", composer="Composer", album="Album", file="File:Song.ogg"):
    return (
        "{{Infobox Music\n"
        f"|name={name}\n"
        f"|composer={composer}\n"
        f"|album={album}\n"
        f"|file={file}\n"
        "}}"
    )


def article_page(title, wikitext):
    return {
        "title": title,
        "revisions": [
            {"slots": {"main": {"content": wikitext, "contentmodel": "wikitext"}}}
        ],
    }


def category_payload(*titles, continuation=None):
    payload = {
        "query": {
            "categorymembers": [{"title": title, "ns": 0} for title in titles]
        }
    }
    if continuation is not None:
        payload["continue"] = continuation
    return payload


def articles_payload(*pages, normalized=(), redirects=()):
    return {
        "query": {
            "pages": list(pages),
            "normalized": list(normalized),
            "redirects": list(redirects),
        }
    }


def metadata(article="Article", file="File:Song.ogg", title="Song"):
    return TrackMetadata(
        article_title=article,
        file_title=file,
        title=title,
        artist="Composer",
        album="Album",
        albums=("Album",),
    )


class CanonicalFileTitleTests(unittest.TestCase):
    def test_normalizes_mediawiki_title_without_casefolding_name(self):
        self.assertEqual(
            canonical_file_title("  file :  my_SONG   and dance.OGG "),
            "File:My SONG and dance.ogg",
        )
        self.assertEqual(
            canonical_file_title("File:___leading.ogg"),
            "File:Leading.ogg",
        )

    def test_rejects_non_file_non_ogg_and_empty_names(self):
        for value in (
            "Song.ogg",
            "Image:Song.ogg",
            "File:Song.mp3",
            "File:.ogg",
            "File:Song.ogg.exe",
            "File:",
            "",
        ):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    canonical_file_title(value)

    def test_non_string_is_rejected(self):
        with self.assertRaises(ValueError):
            canonical_file_title(None)


class InfoboxParsingTests(unittest.TestCase):
    def test_parses_basic_metadata_and_canonical_file(self):
        result = parse_infobox_music(
            infobox(file="[[file:my_song.ogg|audio]]"), "Article Title"
        )
        self.assertEqual(
            result,
            TrackMetadata(
                article_title="Article Title",
                file_title="File:My song.ogg",
                title="Song",
                artist="Composer",
                album="Album",
                albums=("Album",),
            ),
        )

    def test_ignores_similarly_named_and_commented_templates(self):
        text = (
            "<!-- {{Infobox Music|file=[[File:Comment.ogg]]}} -->"
            "{{Infobox Music2|file=[[File:Wrong.ogg]]}}"
            "{{Infobox Musical|file=[[File:Also Wrong.ogg]]}}"
            + infobox(file="File:Right.ogg")
        )
        result = parse_infobox_music(text)
        self.assertIsNotNone(result)
        self.assertEqual(result.file_title, "File:Right.ogg")

    def test_unbalanced_or_missing_infobox_returns_none(self):
        self.assertIsNone(parse_infobox_music("{{Infobox Music|file=File:A.ogg"))
        self.assertIsNone(parse_infobox_music("{{Infobox Music2|file=File:A.ogg}}"))
        self.assertIsNone(parse_infobox_music("plain article"))

    def test_nested_templates_links_and_pipes_do_not_end_infobox_early(self):
        text = (
            "{{Infobox Music\n"
            "|name={{nowrap|''[[Target page|Displayed ''Name'']]''}}\n"
            "|composer={{ubl|[[Person One|Alice]]|[[Person Two|Bob]]}}\n"
            "|album={{small|[[Album target|Album &amp; More]]}}\n"
            "|file={{audio link|1=[[File:Nested_Song.ogg|listen]]}}\n"
            "|ignored={{Some template|a=b|c=d}}\n"
            "}}"
        )
        result = parse_infobox_music(text, "Nested")
        self.assertEqual(result.title, "Displayed Name")
        self.assertEqual(result.artist, "Alice; Bob")
        self.assertEqual(result.album, "Album & More")
        self.assertEqual(result.file_title, "File:Nested Song.ogg")

    def test_wiki_links_use_display_then_target_and_clean_formatting(self):
        result = parse_infobox_music(
            infobox(
                name="'''[[Target|Display]]''' and [[Plain_target]]<!-- hidden -->",
                composer="<span>[[Composer target|Composer Name]]</span>",
                album="''[[Album_target]]''<br>&#50;",
            )
        )
        self.assertEqual(result.title, "Display and Plain target")
        self.assertEqual(result.artist, "Composer Name")
        self.assertEqual(result.album, "Album target 2")

    def test_multiple_composers_become_clean_semicolon_list(self):
        for composer in (
            "[[A|Alice]]<br>[[B|Bob]]<br />[[A|Alice]]",
            "Alice, Bob; Alice",
            "Alice and Bob",
            "* Alice\n* Bob",
            "{{plainlist|* [[A|Alice]]|* [[B|Bob]]}}",
        ):
            with self.subTest(composer=composer):
                result = parse_infobox_music(infobox(composer=composer))
                self.assertEqual(result.artist, "Alice; Bob")

    def test_multiple_album_links_are_split_into_structured_values(self):
        for album in (
            "''[[Album One]]'', ''[[Target|Album Two]]''",
            "''[[Album One]]''<br>''[[Target|Album Two]]''",
        ):
            with self.subTest(album=album):
                result = parse_infobox_music(infobox(album=album))
                self.assertEqual(result.albums, ("Album One", "Album Two"))
                self.assertEqual(result.album, "Album One; Album Two")

    def test_role_annotation_separates_the_following_composer(self):
        result = parse_infobox_music(
            infobox(composer="Iain Hetherington (Original) Grace Docksey")
        )
        self.assertEqual(
            result.artist, "Iain Hetherington (Original); Grace Docksey"
        )

    def test_missing_optional_fields_stay_empty(self):
        result = parse_infobox_music(
            "{{Infobox Music|file=File:Only File.ogg}}", "Only Article"
        )
        self.assertEqual(result.title, "")
        self.assertEqual(result.artist, "")
        self.assertEqual(result.album, "")
        self.assertEqual(result.article_title, "Only Article")

    def test_file_must_explicitly_identify_one_file_ogg(self):
        for file_value in (
            "Song.ogg",
            "[[Song.ogg]]",
            "File:Song.mp3",
            "[[File:Song.mp3]]",
            "",
        ):
            with self.subTest(file_value=file_value):
                self.assertIsNone(parse_infobox_music(infobox(file=file_value)))

    def test_conflicting_file_targets_are_not_silently_selected(self):
        result = parse_infobox_music(
            infobox(file="[[File:One.ogg|One]]<br>[[File:Two.ogg|Two]]")
        )
        self.assertIsNone(result)

    def test_file_display_text_is_not_a_conflicting_target(self):
        result = parse_infobox_music(
            infobox(file="[[File:One.ogg|File:Two.ogg]]")
        )
        self.assertIsNotNone(result)
        self.assertEqual(result.file_title, "File:One.ogg")

    def test_duplicate_file_parameters_must_agree(self):
        agreeing = (
            "{{Infobox Music|file=File:Same.ogg|file=[[file:same.ogg]]}}"
        )
        self.assertEqual(
            parse_infobox_music(agreeing).file_title, "File:Same.ogg"
        )
        conflicting = "{{Infobox Music|file=File:One.ogg|file=File:Two.ogg}}"
        self.assertIsNone(parse_infobox_music(conflicting))


class BuildTrackLookupTests(unittest.TestCase):
    @patch("track_metadata.get_json")
    def test_category_continuations_and_article_batches(self, get_json):
        get_json.side_effect = [
            category_payload("First", continuation={"cmcontinue": "next", "continue": "-||"}),
            category_payload("Second", "First"),
            articles_payload(
                article_page("First", infobox(name="One", file="File:One.ogg")),
                article_page("Second", infobox(name="Two", file="File:Two.ogg")),
            ),
        ]

        lookup = build_track_lookup(
            object(), categories=("Category:Tracks",), batch_size=50
        )

        self.assertEqual(lookup.article_count, 2)
        self.assertEqual(set(lookup.entries), {"File:One.ogg", "File:Two.ogg"})
        category_calls = [get_json.call_args_list[0], get_json.call_args_list[1]]
        self.assertEqual(
            category_calls[0].args[1]["cmnamespace"], 0
        )
        self.assertEqual(category_calls[0].args[1]["cmlimit"], 500)
        self.assertEqual(category_calls[1].args[1]["cmcontinue"], "next")
        article_params = get_json.call_args_list[2].args[1]
        self.assertEqual(article_params["prop"], "revisions")
        self.assertEqual(article_params["rvprop"], "content")
        self.assertEqual(article_params["rvslots"], "main")
        self.assertEqual(article_params["redirects"], "1")

    @patch("track_metadata.get_json")
    def test_batch_size_splits_article_requests(self, get_json):
        get_json.side_effect = [
            category_payload("One", "Two"),
            articles_payload(
                article_page("One", infobox(file="File:One.ogg"))
            ),
            articles_payload(
                article_page("Two", infobox(file="File:Two.ogg"))
            ),
        ]
        lookup = build_track_lookup(
            object(), categories=("Category:Tracks",), batch_size=1
        )
        self.assertEqual(lookup.article_count, 2)
        self.assertEqual(get_json.call_args_list[1].args[1]["titles"], "One")
        self.assertEqual(get_json.call_args_list[2].args[1]["titles"], "Two")

    @patch("track_metadata.get_json")
    def test_normalized_and_redirect_aliases_are_deduplicated(self, get_json):
        get_json.side_effect = [
            category_payload("old_name", "Canonical Article", "Missing"),
            articles_payload(
                article_page(
                    "Canonical Article",
                    infobox(name="Canonical", file="File:Shared.ogg"),
                ),
                {"title": "Missing", "missing": True},
                normalized=[{"from": "old_name", "to": "Old name"}],
                redirects=[{"from": "Old name", "to": "Canonical Article"}],
            ),
        ]

        lookup = build_track_lookup(
            object(), categories=("Category:Tracks",)
        )

        self.assertEqual(lookup.article_count, 2)
        self.assertEqual(list(lookup.entries), ["File:Shared.ogg"])
        self.assertEqual(
            lookup.entries["File:Shared.ogg"].article_title,
            "Canonical Article",
        )
        self.assertEqual(lookup.ambiguous, {})
        self.assertTrue(any("Missing" in warning for warning in lookup.warnings))

    @patch("track_metadata.get_json")
    def test_chained_redirects_across_batches_prefer_final_page(self, get_json):
        final_page = article_page(
            "Final Article", infobox(name="Final", file="File:Final.ogg")
        )
        get_json.side_effect = [
            category_payload("Old Article", "Middle Article", "Final Article"),
            articles_payload(
                article_page("Middle Article", "#REDIRECT [[Final Article]]"),
                redirects=[{"from": "Old Article", "to": "Middle Article"}],
            ),
            articles_payload(
                final_page,
                redirects=[{"from": "Middle Article", "to": "Final Article"}],
            ),
            articles_payload(final_page),
        ]

        lookup = build_track_lookup(
            object(), categories=("Category:Tracks",), batch_size=1
        )

        self.assertEqual(lookup.article_count, 1)
        self.assertEqual(list(lookup.entries), ["File:Final.ogg"])
        self.assertEqual(
            lookup.entries["File:Final.ogg"].article_title, "Final Article"
        )

    @patch("track_metadata.get_json")
    def test_multiple_categories_and_repeated_articles_are_deduplicated(self, get_json):
        get_json.side_effect = [
            category_payload("One", "Two"),
            category_payload("Two", "Three"),
            articles_payload(
                article_page("One", infobox(file="File:One.ogg")),
                article_page("Two", infobox(file="File:Two.ogg")),
                article_page("Three", infobox(file="File:Three.ogg")),
            ),
        ]
        lookup = build_track_lookup(
            object(), categories=("Category:A", "Category:B", "Category:A")
        )
        self.assertEqual(lookup.article_count, 3)
        self.assertEqual(get_json.call_count, 3)
        self.assertEqual(
            get_json.call_args_list[2].args[1]["titles"], "One|Two|Three"
        )

    @patch("track_metadata.get_json")
    def test_distinct_articles_claiming_file_are_ambiguous(self, get_json):
        get_json.side_effect = [
            category_payload("Article B", "Article A", "Article C", "Unique"),
            articles_payload(
                article_page("Article B", infobox(file="File:Shared.ogg")),
                article_page("Article A", infobox(file="file:shared.ogg")),
                article_page("Article C", infobox(file="File:Shared.ogg")),
                article_page("Unique", infobox(file="File:Unique.ogg")),
            ),
        ]

        lookup = build_track_lookup(
            object(), categories=("Category:Tracks",)
        )

        self.assertNotIn("File:Shared.ogg", lookup.entries)
        self.assertEqual(
            lookup.ambiguous["File:Shared.ogg"],
            ("Article A", "Article B", "Article C"),
        )
        self.assertIn("File:Unique.ogg", lookup.entries)
        self.assertTrue(
            any("multiple articles" in warning for warning in lookup.warnings)
        )

    @patch("track_metadata.get_json")
    def test_missing_infobox_content_and_fields_produce_warnings(self, get_json):
        get_json.side_effect = [
            category_payload("No Infobox", "No Content", "Incomplete"),
            articles_payload(
                article_page("No Infobox", "Plain text"),
                {"title": "No Content", "revisions": []},
                article_page("Incomplete", "{{Infobox Music|file=File:Incomplete.ogg}}"),
            ),
        ]
        lookup = build_track_lookup(
            object(), categories=("Category:Tracks",)
        )
        self.assertEqual(lookup.article_count, 3)
        self.assertIn("File:Incomplete.ogg", lookup.entries)
        warnings = "\n".join(lookup.warnings)
        self.assertIn("No Infobox", warnings)
        self.assertIn("No Content", warnings)
        self.assertIn("title, artist", warnings)
        self.assertNotIn("album", warnings)

    @patch("track_metadata.get_json")
    def test_missing_album_alone_does_not_warn(self, get_json):
        get_json.side_effect = [
            category_payload("Complete Except Album"),
            articles_payload(
                article_page(
                    "Complete Except Album",
                    infobox(
                        name="Song",
                        composer="Composer",
                        album="",
                        file="File:Song.ogg",
                    ),
                )
            ),
        ]

        lookup = build_track_lookup(
            object(), categories=("Category:Tracks",)
        )

        self.assertEqual(lookup.warnings, [])
        self.assertEqual(lookup.entries["File:Song.ogg"].album, "")

    @patch("track_metadata.get_json")
    def test_conflicting_infobox_file_has_diagnostic_warning(self, get_json):
        get_json.side_effect = [
            category_payload("Conflict"),
            articles_payload(
                article_page(
                    "Conflict", infobox(file="File:One.ogg<br>File:Two.ogg")
                )
            ),
        ]
        lookup = build_track_lookup(
            object(), categories=("Category:Tracks",)
        )
        self.assertEqual(lookup.entries, {})
        self.assertIn("conflicting File targets", lookup.warnings[0])

    @patch("track_metadata.get_json")
    def test_repeated_category_continuation_fails_closed(self, get_json):
        get_json.return_value = category_payload(
            "One", continuation={"cmcontinue": "same"}
        )
        with self.assertRaises(HttpClientError):
            build_track_lookup(object(), categories=("Category:Tracks",))

    @patch("track_metadata.get_json")
    def test_invalid_batch_size_makes_no_requests(self, get_json):
        for batch_size in (0, 51, True, 1.5):
            with self.subTest(batch_size=batch_size):
                with self.assertRaises(ValueError):
                    build_track_lookup(
                        object(), categories=(), batch_size=batch_size
                    )
        get_json.assert_not_called()


class GetTrackMetadataTests(unittest.TestCase):
    def test_default_lookup_factories_are_independent(self):
        first = TrackLookup()
        second = TrackLookup()
        first.entries["File:A.ogg"] = metadata(file="File:A.ogg")
        first.warnings.append("warning")
        self.assertEqual(second.entries, {})
        self.assertEqual(second.warnings, [])

    def test_all_normalized_aliases_resolve_to_one_entry(self):
        record = metadata(file="File:My Song.ogg")
        lookup = TrackLookup(entries={"File:My Song.ogg": record})
        result, diagnostics = get_track_metadata(
            lookup,
            "file:my_Song.ogg",
            "File: My   Song.ogg",
            "File:My_Song.ogg",
        )
        self.assertIs(result, record)
        self.assertEqual(diagnostics, [])

    def test_unknown_and_invalid_aliases_return_diagnostics(self):
        lookup = TrackLookup(entries={"File:Known.ogg": metadata(file="File:Known.ogg")})
        result, diagnostics = get_track_metadata(
            lookup, "File:Known.ogg", "File:Unknown.ogg", "not-a-file"
        )
        self.assertIsNone(result)
        self.assertTrue(any("Unknown.ogg" in item for item in diagnostics))
        self.assertTrue(any("Invalid File title" in item for item in diagnostics))

    def test_ambiguous_alias_wins_over_other_valid_alias(self):
        record = metadata()
        lookup = TrackLookup(
            entries={"File:Known.ogg": record},
            ambiguous={"File:Shared.ogg": ("Article A", "Article B")},
        )
        result, diagnostics = get_track_metadata(
            lookup, "File:Known.ogg", "File:Shared.ogg"
        )
        self.assertIsNone(result)
        self.assertTrue(any("ambiguous" in item for item in diagnostics))
        self.assertTrue(any("Article A, Article B" in item for item in diagnostics))

    def test_entry_cannot_coexist_with_ambiguous_mapping(self):
        record = metadata()
        lookup = TrackLookup(
            entries={"File:Song.ogg": record},
            ambiguous={"File:Song.ogg": ("Article", "Other")},
        )
        result, diagnostics = get_track_metadata(lookup, "File:Song.ogg")
        self.assertIsNone(result)
        self.assertTrue(any("both an entry" in item for item in diagnostics))

    def test_distinct_file_entries_are_a_conflict(self):
        lookup = TrackLookup(
            entries={
                "File:One.ogg": metadata(article="One", file="File:One.ogg"),
                "File:Two.ogg": metadata(article="Two", file="File:Two.ogg"),
            }
        )
        result, diagnostics = get_track_metadata(
            lookup, "File:One.ogg", "File:Two.ogg"
        )
        self.assertIsNone(result)
        self.assertTrue(any("distinct File titles" in item for item in diagnostics))

    def test_no_titles_is_an_error(self):
        result, diagnostics = get_track_metadata(TrackLookup())
        self.assertIsNone(result)
        self.assertTrue(diagnostics)


if __name__ == "__main__":
    unittest.main()
