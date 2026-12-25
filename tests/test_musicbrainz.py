import json
import os
import tempfile
import unittest
from dataclasses import FrozenInstanceError
from pathlib import Path
from unittest.mock import patch

import requests

from musicbrainz import (
    APP_NAME,
    APP_VERSION,
    CACHE_VERSION,
    CONTACT_URL,
    DEFAULT_USER_AGENT,
    DETAIL_URL,
    MAX_ATTEMPTS,
    REQUEST_TIMEOUT,
    SEARCH_URL,
    TRACK_TITLE_ALIASES,
    MusicBrainzResolver,
    ReleaseMatch,
    TrackIdentity,
    _artist_credit,
    _credit_matches,
    _normalize_album,
    _titles_match,
)
from http_client import HttpClientError

RELEASE_ID = "11111111-1111-4111-8111-111111111111"
OTHER_RELEASE_ID = "22222222-2222-4222-8222-222222222222"
RELEASE_GROUP_ID = "33333333-3333-4333-8333-333333333333"
RECORDING_ID = "44444444-4444-4444-8444-444444444444"
TRACK_ID = "55555555-5555-4555-8555-555555555555"


def artist_credit(name):
    return [{"name": name, "artist": {"name": name}, "joinphrase": ""}]


def release_summary(release_id=RELEASE_ID, title="Test Album", group_id=RELEASE_GROUP_ID):
    summary = {"id": release_id, "title": title}
    if group_id is not None:
        summary["release-group"] = {"id": group_id}
    return summary


def release_detail(
    release_id=RELEASE_ID,
    title="Test Album",
    release_artist="Test Artist",
    tracks=None,
    detail_id=None,
    group_id=RELEASE_GROUP_ID,
):
    if tracks is None:
        tracks = [("First Song", "Test Artist"), ("Second Song", "Test Artist")]
    detail = {
        "id": release_id if detail_id is None else detail_id,
        "title": title,
        "media": [
            {
                "tracks": [
                    {
                        "id": TRACK_ID,
                        "title": track_title,
                        "recording": {
                            "id": RECORDING_ID,
                            "title": track_title,
                            **(
                                {"artist-credit": artist_credit(track_artist)}
                                if track_artist is not None
                                else {}
                            ),
                        },
                    }
                    for track_title, track_artist in tracks
                ]
            }
        ],
    }
    if release_artist is not None:
        detail["artist-credit"] = artist_credit(release_artist)
    if group_id is not None:
        detail["release-group"] = {"id": group_id}
    return detail


def search_payload(*releases):
    return {"count": len(releases), "releases": list(releases)}


class FakeResponse:
    def __init__(
        self, payload=None, status_code=200, json_error=None, headers=None
    ):
        self.payload = payload
        self.status_code = status_code
        self.json_error = json_error
        self.headers = headers or {}
        self.closed = False

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(
                f"HTTP {self.status_code}", response=self
            )

    def json(self):
        if self.json_error is not None:
            raise self.json_error
        return self.payload

    def close(self):
        self.closed = True


class FakeSession:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        if not self.responses:
            raise AssertionError("Unexpected HTTP request")
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


class FakeClock:
    def __init__(self):
        self.now = 100.0
        self.sleeps = []

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


class MusicBrainzResolverTests(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.cache_path = Path(self.temporary_directory.name) / "musicbrainz.json"
        self.tracks = [
            TrackIdentity("First Song", "Test Artist"),
            TrackIdentity("Second Song", "Test Artist"),
        ]

    def tearDown(self):
        self.temporary_directory.cleanup()

    def resolver(self, session, **kwargs):
        kwargs.setdefault("delay", 0)
        return MusicBrainzResolver(
            session=session,
            cache_path=kwargs.pop("cache_path", self.cache_path),
            **kwargs,
        )

    def confident_session(self, detail=None):
        return FakeSession(
            FakeResponse(search_payload(release_summary())),
            FakeResponse(release_detail() if detail is None else detail),
        )

    def test_public_dataclasses_are_frozen_and_have_defaults(self):
        track = TrackIdentity("Song")
        self.assertEqual(track.artist, "")
        self.assertEqual(
            ReleaseMatch(status="missing"),
            ReleaseMatch(status="missing", release_id="", candidates=(), detail=""),
        )
        with self.assertRaises(FrozenInstanceError):
            track.title = "Other"

    def test_album_normalization_handles_suffixes_and_punctuation(self):
        self.assertEqual(
            _normalize_album("RuneScape: Kebos Lowlands (OSRS)"),
            _normalize_album("RuneScape: Kebos Lowlands"),
        )
        self.assertEqual(
            _normalize_album(
                "RuneScape: Desert Treasure II: The Fallen Empire (Original Soundtrack)"
            ),
            _normalize_album("RuneScape: Desert Treasure II - The Fallen Empire"),
        )
        self.assertEqual(CACHE_VERSION, 3)

    def test_reviewed_track_title_aliases_are_specific(self):
        for supplied, variants in TRACK_TITLE_ALIASES.items():
            for variant in variants:
                with self.subTest(supplied=supplied, variant=variant):
                    self.assertTrue(_titles_match(supplied, variant))
            self.assertFalse(_titles_match(supplied, "unrelated title"))

    def test_artist_aliases_and_role_aware_requirements(self):
        self.assertTrue(
            _credit_matches(
                "artur baryshev", _artist_credit(artist_credit("Arthur Baryshev"))
            )
        )
        self.assertTrue(
            _credit_matches(
                "chris jolley", _artist_credit(artist_credit("Chris Jolly"))
            )
        )
        self.assertTrue(
            _credit_matches(
                "adam bond (original)", _artist_credit(artist_credit("Adam Bond"))
            )
        )
        self.assertFalse(
            _credit_matches(
                "adam bond (original)",
                _artist_credit(artist_credit("Julian Surma")),
            )
        )
        self.assertTrue(
            _credit_matches(
                "composer one; optional arranger",
                _artist_credit(artist_credit("Composer One")),
            )
        )
        self.assertFalse(
            _credit_matches(
                "composer one (original); optional arranger",
                _artist_credit(artist_credit("Optional Arranger")),
            )
        )

    def test_default_user_agent_includes_project_contact_url(self):
        self.assertEqual(
            CONTACT_URL, "https://github.com/ThaChillera/osrs-wiki-music-scraper"
        )
        self.assertEqual(
            DEFAULT_USER_AGENT, f"{APP_NAME}/{APP_VERSION} ({CONTACT_URL})"
        )
        with patch.dict(os.environ, {}, clear=True):
            resolver = self.resolver(FakeSession())
        self.assertEqual(resolver.user_agent, DEFAULT_USER_AGENT)

    def test_transient_attempt_cap_is_sixty(self):
        self.assertEqual(MAX_ATTEMPTS, 60)

    def test_owned_session_uses_required_socks_proxy(self):
        proxy = "socks5h://user:password@proxy.invalid:1080"
        with patch.dict(os.environ, {"MY_SOCKS_PROXY_URL": proxy}, clear=True):
            resolver = MusicBrainzResolver(
                cache_path=self.cache_path,
                user_agent="proxy-test/1.0",
            )
        try:
            self.assertEqual(resolver.session.proxies["http"], proxy)
            self.assertEqual(resolver.session.proxies["https"], proxy)
            self.assertFalse(resolver.session.trust_env)
            self.assertEqual(
                resolver.session.headers["User-Agent"], "proxy-test/1.0"
            )
        finally:
            resolver.close()

    def test_owned_session_fails_closed_without_proxy(self):
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(HttpClientError):
                MusicBrainzResolver(cache_path=self.cache_path)

    def test_confident_match_uses_normalized_release_artist_and_track_evidence(self):
        session = self.confident_session()
        resolver = self.resolver(session)

        result = resolver.resolve(
            "  Tést   Album! ",
            [
                TrackIdentity(" FIRST   song ", "test artist"),
                TrackIdentity("Second Song", "Test Artist"),
            ],
        )

        self.assertEqual(result.status, "matched")
        self.assertEqual(result.release_id, RELEASE_ID)
        self.assertEqual(result.candidates, ())
        self.assertNotEqual(result.release_id, RELEASE_GROUP_ID)
        self.assertNotEqual(result.release_id, RECORDING_ID)
        self.assertNotEqual(result.release_id, TRACK_ID)
        self.assertEqual(
            [call[0] for call in session.calls],
            [SEARCH_URL, DETAIL_URL.format(release_id=RELEASE_ID)],
        )
        search_params = session.calls[0][1]["params"]
        self.assertEqual(search_params["fmt"], "json")
        self.assertEqual(search_params["query"], 'release:"test album"')
        detail_params = session.calls[1][1]["params"]
        self.assertEqual(detail_params["inc"], "artist-credits+recordings")
        self.assertEqual(detail_params["fmt"], "json")
        for url, _ in session.calls:
            self.assertNotIn("release-group", url)
            self.assertNotIn("cover", url.lower())

    def test_release_artist_can_supply_track_artist_evidence(self):
        detail = release_detail(
            tracks=[("First Song", None), ("Second Song", None)]
        )
        result = self.resolver(self.confident_session(detail)).resolve(
            "Test Album", self.tracks
        )
        self.assertEqual(result.status, "matched")
        self.assertEqual(result.release_id, RELEASE_ID)

    def test_additional_composers_are_optional_when_primary_matches(self):
        detail = release_detail(
            release_artist=None,
            tracks=[("First Song", None), ("Second Song", None)],
        )
        detail["artist-credit"] = artist_credit("Composer One") + artist_credit(
            "Composer Two"
        )
        tracks = [
            TrackIdentity("First Song", "Composer One; Composer Two"),
            TrackIdentity("Second Song", "Composer One; Composer Two"),
        ]
        result = self.resolver(self.confident_session(detail)).resolve(
            "Test Album", tracks
        )
        self.assertEqual(result.status, "matched")

        different_arranger = [
            TrackIdentity("First Song", "Composer One; Someone Else"),
            TrackIdentity("Second Song", "Composer One; Composer Two"),
        ]
        additional = self.resolver(
            self.confident_session(detail),
            cache_path=Path(self.temporary_directory.name) / "additional-artist.json",
        ).resolve("Test Album", different_arranger)
        self.assertEqual(additional.status, "matched")

    def test_matched_recording_artist_can_supply_artist_evidence(self):
        detail = release_detail(
            release_artist=None,
            tracks=[
                ("First Song", "Recording Artist"),
                ("Second Song", "Recording Artist"),
            ],
        )
        tracks = [
            TrackIdentity("First Song", "recording artist"),
            TrackIdentity("Second Song", "Recording Artist"),
        ]
        result = self.resolver(self.confident_session(detail)).resolve(
            "Test Album", tracks
        )
        self.assertEqual(result.status, "matched")

    def test_exact_titles_with_wrong_artist_are_missing(self):
        detail = release_detail(
            release_artist="Someone Else",
            tracks=[("First Song", "Someone Else"), ("Second Song", "Someone Else")],
        )
        result = self.resolver(self.confident_session(detail)).resolve(
            "Test Album", self.tracks
        )
        self.assertEqual(result.status, "missing")
        self.assertEqual(result.release_id, "")

    def test_every_supplied_distinct_track_must_be_present(self):
        detail = release_detail(tracks=[("First Song", "Test Artist")])
        result = self.resolver(self.confident_session(detail)).resolve(
            "Test Album", self.tracks
        )
        self.assertEqual(result.status, "missing")

    def test_blank_supplied_artist_still_requires_artist_evidence(self):
        detail = release_detail(
            release_artist=None,
            tracks=[("First Song", None), ("Second Song", None)],
        )
        tracks = [TrackIdentity("First Song"), TrackIdentity("Second Song")]
        result = self.resolver(self.confident_session(detail)).resolve(
            "Test Album", tracks
        )
        self.assertEqual(result.status, "missing")

    def test_blank_supplied_artist_cannot_confirm_a_release(self):
        detail = release_detail(
            tracks=[("First Song", None), ("Second Song", None)]
        )
        tracks = [TrackIdentity("First Song"), TrackIdentity("Second Song")]
        result = self.resolver(self.confident_session(detail)).resolve(
            "Test Album", tracks
        )
        self.assertEqual(result.status, "missing")
        self.assertEqual(result.release_id, "")

    def test_no_search_candidates_is_missing(self):
        session = FakeSession(FakeResponse(search_payload()))
        result = self.resolver(session).resolve("Test Album", self.tracks)
        self.assertEqual(result.status, "missing")
        self.assertEqual(len(session.calls), 1)

    def test_raw_title_query_is_used_as_a_fallback(self):
        session = FakeSession(
            FakeResponse(search_payload()),
            FakeResponse(search_payload(release_summary())),
            FakeResponse(release_detail()),
        )
        result = self.resolver(session).resolve("Tést Album", self.tracks)

        self.assertEqual(result.status, "matched")
        self.assertEqual(
            [call[1]["params"]["query"] for call in session.calls[:2]],
            ['release:"test album"', 'release:"Tést Album"'],
        )

    def test_nonexact_search_title_is_rejected_without_detail_request(self):
        session = FakeSession(
            FakeResponse(search_payload(release_summary(title="Other Album")))
        )
        result = self.resolver(session).resolve("Test Album", self.tracks)
        self.assertEqual(result.status, "missing")
        self.assertEqual(len(session.calls), 1)

    def test_multiple_plausible_releases_are_ambiguous(self):
        session = FakeSession(
            FakeResponse(
                search_payload(
                    release_summary(RELEASE_ID),
                    release_summary(OTHER_RELEASE_ID),
                )
            ),
            FakeResponse(release_detail(RELEASE_ID)),
            FakeResponse(release_detail(OTHER_RELEASE_ID)),
        )
        result = self.resolver(session).resolve("Test Album", self.tracks)
        self.assertEqual(result.status, "ambiguous")
        self.assertEqual(result.release_id, "")
        self.assertEqual(result.candidates, (RELEASE_ID, OTHER_RELEASE_ID))

    def test_release_group_id_in_search_is_never_used_as_release_id(self):
        session = FakeSession(
            FakeResponse(
                search_payload(
                    release_summary(RELEASE_GROUP_ID, group_id=RELEASE_GROUP_ID)
                )
            )
        )
        result = self.resolver(session).resolve("Test Album", self.tracks)
        self.assertEqual(result.status, "ambiguous")
        self.assertEqual(result.release_id, "")
        self.assertNotIn(RELEASE_GROUP_ID, result.candidates)
        self.assertEqual(len(session.calls), 1)

    def test_detail_with_wrong_or_release_group_uuid_is_rejected(self):
        session = FakeSession(
            FakeResponse(search_payload(release_summary())),
            FakeResponse(
                release_detail(
                    detail_id=RELEASE_GROUP_ID,
                    group_id=RELEASE_GROUP_ID,
                )
            ),
        )
        result = self.resolver(session).resolve("Test Album", self.tracks)
        self.assertEqual(result.status, "ambiguous")
        self.assertEqual(result.release_id, "")
        self.assertNotEqual(result.release_id, RELEASE_GROUP_ID)
        self.assertEqual(result.candidates, (RELEASE_ID,))

    def test_truncated_candidate_set_is_ambiguous_even_with_one_match(self):
        session = FakeSession(
            FakeResponse(
                {
                    "count": 2,
                    "releases": [
                        release_summary(RELEASE_ID),
                        release_summary(OTHER_RELEASE_ID),
                    ],
                }
            ),
            FakeResponse(release_detail()),
        )
        result = self.resolver(session, max_candidates=1).resolve(
            "Test Album", self.tracks
        )
        self.assertEqual(result.status, "ambiguous")
        self.assertEqual(result.candidates, (RELEASE_ID,))

    def test_request_starts_are_paced_and_user_agent_and_timeout_are_sent(self):
        clock = FakeClock()
        session = self.confident_session()
        with patch.dict(os.environ, {}, clear=True):
            resolver = self.resolver(
                session,
                delay=1.0,
                clock=clock.monotonic,
                sleeper=clock.sleep,
            )
            result = resolver.resolve("Test Album", self.tracks)

        self.assertEqual(result.status, "matched")
        self.assertEqual(clock.sleeps, [1.0])
        for _, kwargs in session.calls:
            self.assertTrue(kwargs["headers"]["User-Agent"].startswith(APP_NAME + "/"))
            self.assertEqual(kwargs["timeout"], REQUEST_TIMEOUT)

    def test_user_agent_environment_and_explicit_override(self):
        cases = ((None, "environment-agent/1.0"), ("explicit-agent/2.0", "explicit-agent/2.0"))
        for index, (explicit, expected) in enumerate(cases):
            with self.subTest(expected=expected):
                session = FakeSession(FakeResponse(search_payload()))
                path = Path(self.temporary_directory.name) / f"agent-{index}.json"
                with patch.dict(
                    os.environ,
                    {"MUSICBRAINZ_USER_AGENT": "environment-agent/1.0"},
                    clear=True,
                ):
                    resolver = self.resolver(
                        session,
                        cache_path=path,
                        user_agent=explicit,
                    )
                    resolver.resolve("Test Album", self.tracks)
                self.assertEqual(
                    session.calls[0][1]["headers"]["User-Agent"], expected
                )

    def test_transient_response_is_retried(self):
        session = FakeSession(
            FakeResponse(status_code=503),
            FakeResponse(search_payload()),
        )
        result = self.resolver(session).resolve("Test Album", self.tracks)
        self.assertEqual(result.status, "missing")
        self.assertEqual(len(session.calls), 2)

    def test_retry_after_is_honored(self):
        clock = FakeClock()
        session = FakeSession(
            FakeResponse(status_code=429, headers={"Retry-After": "2"}),
            FakeResponse(search_payload()),
        )
        resolver = self.resolver(
            session,
            clock=clock.monotonic,
            sleeper=clock.sleep,
        )

        result = resolver.resolve("Test Album", self.tracks)

        self.assertEqual(result.status, "missing")
        self.assertEqual(clock.sleeps, [2.0])

    def test_transient_retries_are_bounded_and_errors_are_not_cached(self):
        session = FakeSession(*(FakeResponse(status_code=503) for _ in range(MAX_ATTEMPTS)))
        result = self.resolver(session).resolve("Test Album", self.tracks)
        self.assertEqual(result.status, "error")
        self.assertEqual(len(session.calls), MAX_ATTEMPTS)
        self.assertFalse(self.cache_path.exists())

        next_session = FakeSession(FakeResponse(search_payload()))
        next_result = self.resolver(next_session).resolve("Test Album", self.tracks)
        self.assertEqual(next_result.status, "missing")
        self.assertEqual(len(next_session.calls), 1)

    def test_connection_and_json_errors_are_sanitized_and_not_cached(self):
        connection_session = FakeSession(
            *(requests.ConnectionError("user:secret@proxy.invalid") for _ in range(MAX_ATTEMPTS))
        )
        connection_result = self.resolver(connection_session).resolve(
            "Test Album", self.tracks
        )
        self.assertEqual(connection_result.status, "error")
        self.assertNotIn("secret", connection_result.detail)
        self.assertNotIn("proxy.invalid", connection_result.detail)
        self.assertFalse(self.cache_path.exists())

        json_session = FakeSession(FakeResponse(json_error=ValueError("bad json")))
        json_result = self.resolver(json_session).resolve("Test Album", self.tracks)
        self.assertEqual(json_result.status, "error")
        self.assertIn("invalid JSON", json_result.detail)
        self.assertFalse(self.cache_path.exists())

    def test_matched_missing_and_ambiguous_cache_hits_make_zero_requests(self):
        for status in ("matched", "missing", "ambiguous"):
            with self.subTest(status=status):
                path = Path(self.temporary_directory.name) / f"{status}.json"
                if status == "matched":
                    first_session = self.confident_session()
                elif status == "missing":
                    first_session = FakeSession(FakeResponse(search_payload()))
                else:
                    first_session = FakeSession(
                        FakeResponse(
                            search_payload(
                                release_summary(RELEASE_ID),
                                release_summary(OTHER_RELEASE_ID),
                            )
                        ),
                        FakeResponse(release_detail(RELEASE_ID)),
                        FakeResponse(release_detail(OTHER_RELEASE_ID)),
                    )
                first = self.resolver(first_session, cache_path=path).resolve(
                    "Test Album", self.tracks
                )
                self.assertEqual(first.status, status)

                second_session = FakeSession()
                second = self.resolver(second_session, cache_path=path).resolve(
                    "Test Album", self.tracks
                )
                self.assertEqual(second, first)
                self.assertEqual(second_session.calls, [])

                payload = json.loads(path.read_text(encoding="utf-8"))
                self.assertEqual(payload["version"], CACHE_VERSION)
                self.assertEqual(len(payload["entries"]), 1)
                entry = next(iter(payload["entries"].values()))
                self.assertEqual(entry["status"], status)

    def test_cache_fingerprint_ignores_track_order_duplicates_and_normalization(self):
        first_session = self.confident_session()
        first = self.resolver(first_session).resolve("Test Album", self.tracks)
        self.assertEqual(first.status, "matched")

        second_session = FakeSession()
        equivalent_tracks = [
            TrackIdentity(" second   song ", "test artist"),
            TrackIdentity("FIRST SONG", "Test Artist"),
            TrackIdentity("First Song", "Test Artist"),
        ]
        second = self.resolver(second_session).resolve(" test album! ", equivalent_tracks)
        self.assertEqual(second, first)
        self.assertEqual(second_session.calls, [])

    def test_malformed_cache_and_invalid_cached_uuid_are_ignored(self):
        self.cache_path.write_text("{broken", encoding="utf-8")
        first_session = FakeSession(FakeResponse(search_payload()))
        first = self.resolver(first_session).resolve("Test Album", self.tracks)
        self.assertEqual(first.status, "missing")
        self.assertEqual(len(first_session.calls), 1)

        payload = json.loads(self.cache_path.read_text(encoding="utf-8"))
        key = next(iter(payload["entries"]))
        payload["entries"][key] = {
            "status": "matched",
            "release_id": "not-a-uuid",
            "candidates": [],
            "detail": "invalid",
        }
        self.cache_path.write_text(json.dumps(payload), encoding="utf-8")

        second_session = FakeSession(FakeResponse(search_payload()))
        second = self.resolver(second_session).resolve("Test Album", self.tracks)
        self.assertEqual(second.status, "missing")
        self.assertEqual(second.release_id, "")
        self.assertEqual(len(second_session.calls), 1)

    def test_empty_track_set_is_missing_without_http_and_is_cached(self):
        first_session = FakeSession()
        first = self.resolver(first_session).resolve("Test Album", [])
        self.assertEqual(first.status, "missing")
        self.assertEqual(first_session.calls, [])

        second_session = FakeSession()
        second = self.resolver(second_session).resolve("Test Album", [])
        self.assertEqual(second, first)
        self.assertEqual(second_session.calls, [])


if __name__ == "__main__":
    unittest.main()
