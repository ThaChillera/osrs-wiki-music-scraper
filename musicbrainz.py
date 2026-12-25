"""Conservative MusicBrainz release matching with a persistent lookup cache."""

import hashlib
import json
import math
import os
import re
import time
import unicodedata
import uuid
from dataclasses import dataclass
from pathlib import Path

import requests

from cache import atomic_write_json
from project_paths import get_musicbrainz_cache_path
from http_client import create_session

APP_NAME = "osrs-wiki-music-scraper"
APP_VERSION = "2.0"
CONTACT_URL = "https://github.com/ThaChillera/osrs-wiki-music-scraper"
DEFAULT_USER_AGENT = f"{APP_NAME}/{APP_VERSION} ({CONTACT_URL})"
SEARCH_URL = "https://musicbrainz.org/ws/2/release/"
DETAIL_URL = "https://musicbrainz.org/ws/2/release/{release_id}"
REQUEST_TIMEOUT = (5, 30)
MAX_ATTEMPTS = 60
TRANSIENT_STATUSES = frozenset({429, 500, 502, 503, 504})
CACHE_VERSION = 3
MAX_SEARCH_LIMIT = 100

# Reviewed wiki-to-MusicBrainz spelling variants. These are deliberately
# one-directional and specific; unrelated titles are never fuzzy-matched.
TRACK_TITLE_ALIASES = {
    "castle wars": ("castlewars",),
    "kourend the magnificent": ("kourend the magnificient",),
    "attack 2": ("attack ii",),
    "the pharaoh": ("the pharoh",),
    "whispering wind": ("whispering winds",),
}
ARTIST_NAME_ALIASES = {
    "artur baryshev": ("arthur baryshev",),
    "chris jolley": ("chris jolly",),
}

_UUID_PATTERN = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
    r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)


@dataclass(frozen=True)
class TrackIdentity:
    title: str
    artist: str = ""


@dataclass(frozen=True)
class ReleaseMatch:
    status: str
    release_id: str = ""
    candidates: tuple[str, ...] = ()
    detail: str = ""


class _MusicBrainzRequestError(RuntimeError):
    """A safe-to-report MusicBrainz request or JSON failure."""


def _normalize(value):
    """Normalize case, accents, punctuation, and whitespace for comparison."""
    decomposed = unicodedata.normalize("NFKD", value.casefold())
    without_accents = "".join(
        character for character in decomposed if not unicodedata.combining(character)
    )
    without_accents = without_accents.replace("&", " and ")
    without_accents = without_accents.replace("'", "").replace("’", "")
    return " ".join(re.sub(r"[^\w]+", " ", without_accents).replace("_", " ").split())


def _normalize_album(value):
    """Normalize an album title and remove known release suffixes."""
    normalized = _normalize(value)
    return re.sub(r"\s+(?:osrs|original soundtrack)$", "", normalized).strip()


def _canonical_uuid(value):
    """Return a canonical UUID only when value has the hyphenated UUID shape."""
    if not isinstance(value, str) or not _UUID_PATTERN.fullmatch(value):
        return None
    try:
        return str(uuid.UUID(value))
    except (ValueError, AttributeError):
        return None


def _artist_credit(value):
    """Return normalized display and individual-name evidence for an artist credit."""
    if isinstance(value, dict):
        items = [value]
    elif isinstance(value, list):
        items = value
    else:
        return "", ()

    parts = []
    names = []
    for item in items:
        if not isinstance(item, dict):
            continue
        name = item.get("name")
        artist = item.get("artist")
        if (not isinstance(name, str) or not name) and isinstance(artist, dict):
            name = artist.get("name")
        if not isinstance(name, str) or not _normalize(name):
            continue
        parts.append(name)
        names.append(_normalize(name))
        joinphrase = item.get("joinphrase", "")
        if isinstance(joinphrase, str):
            parts.append(joinphrase)

    return _normalize("".join(parts)), tuple(names)


_ORIGINAL_ROLE_RE = re.compile(r"\s*\(\s*original\s*\)\s*", re.IGNORECASE)


def _normalize_supplied_artist(value):
    """Normalize composer names while preserving explicit original roles."""
    parts = []
    for part in value.split(";"):
        is_original = bool(_ORIGINAL_ROLE_RE.search(part))
        name = _normalize(_ORIGINAL_ROLE_RE.sub("", part))
        if name:
            parts.append(name + (" (original)" if is_original else ""))
    return ";".join(parts)


def _artist_name_variants(value):
    normalized = _normalize(value)
    return frozenset((normalized, *ARTIST_NAME_ALIASES.get(normalized, ())))


def _required_artists(supplied_artist):
    """Return original composers, or the primary composer when role is unstated.

    Additional arrangers remain useful diagnostic evidence but are not mandatory
    for a match, since releases often credit only the original composer.
    """
    parsed = []
    for part in supplied_artist.split(";"):
        is_original = bool(_ORIGINAL_ROLE_RE.search(part))
        name = _normalize(_ORIGINAL_ROLE_RE.sub("", part))
        if name:
            parsed.append((name, is_original))
    originals = tuple(name for name, is_original in parsed if is_original)
    if originals:
        return originals
    return tuple(name for name, _ in parsed[:1])


def _credit_matches(supplied_artist, credit):
    """Match required composers while allowing additional arrangers to differ."""
    if not supplied_artist:
        return False
    required = _required_artists(supplied_artist)
    if not required:
        return False

    display, names = credit
    candidate_names = set()
    for name in names:
        candidate_names.update(_artist_name_variants(name))
    for required_name in required:
        variants = _artist_name_variants(required_name)
        if variants & candidate_names:
            continue
        if len(required) == 1 and variants & _artist_name_variants(display):
            continue
        return False
    return True


def _titles_match(supplied_title, candidate_title):
    return candidate_title == supplied_title or candidate_title in TRACK_TITLE_ALIASES.get(
        supplied_title, ()
    )


def _track_title(track, recording):
    if isinstance(recording, dict):
        title = recording.get("title")
        if isinstance(title, str) and _normalize(title):
            return title
    title = track.get("title")
    return title if isinstance(title, str) else ""


def _evaluate_release(detail, release_id, album, tracks):
    """Classify one detail response as plausible, rejected, or inconclusive."""
    detail_id = _canonical_uuid(detail.get("id"))
    release_group = detail.get("release-group")
    group_id = (
        _canonical_uuid(release_group.get("id"))
        if isinstance(release_group, dict)
        else None
    )
    if detail_id != release_id or group_id == release_id:
        return "inconclusive", "Release detail did not confirm the requested release UUID."

    title = detail.get("title")
    if not isinstance(title, str) or not _normalize(title):
        return "inconclusive", "Release detail had no usable title."
    if _normalize_album(title) != album:
        return "rejected", "Release title did not exactly match after normalization."

    media = detail.get("media")
    if not isinstance(media, list):
        return "inconclusive", "Release detail had no usable media track listing."

    release_credit = _artist_credit(detail.get("artist-credit"))
    candidate_tracks = []
    malformed_listing = False
    for medium in media:
        if not isinstance(medium, dict) or not isinstance(medium.get("tracks"), list):
            malformed_listing = True
            continue
        for track in medium["tracks"]:
            if not isinstance(track, dict):
                malformed_listing = True
                continue
            recording = track.get("recording")
            if recording is not None and not isinstance(recording, dict):
                malformed_listing = True
                recording = None
            track_title = _track_title(track, recording)
            if not _normalize(track_title):
                malformed_listing = True
                continue
            recording_credit = (
                _artist_credit(recording.get("artist-credit"))
                if isinstance(recording, dict)
                else ("", ())
            )
            candidate_tracks.append(
                (
                    _normalize(track_title),
                    recording_credit,
                    _artist_credit(track.get("artist-credit")),
                )
            )

    if not candidate_tracks:
        if malformed_listing:
            return "inconclusive", "Release detail contained a malformed track listing."
        return "rejected", "Release detail contained no tracks."

    for supplied_title, supplied_artist in tracks:
        track_matched = False
        for candidate_title, recording_credit, track_credit in candidate_tracks:
            if not _titles_match(supplied_title, candidate_title):
                continue
            credits = (recording_credit, track_credit, release_credit)
            if any(_credit_matches(supplied_artist, credit) for credit in credits):
                track_matched = True
                break
        if not track_matched:
            if malformed_listing:
                return "inconclusive", "Release track listing was incomplete."
            return "rejected", "A supplied track title or artist was not evidenced."

    if malformed_listing:
        return "inconclusive", "Release detail contained a malformed track listing."
    return "plausible", ""


def _ordered_unique(values):
    return tuple(dict.fromkeys(value for value in values if value))


class MusicBrainzResolver:
    """Resolve album track sets to conservative MusicBrainz release UUID matches."""

    def __init__(
        self,
        session=None,
        cache_path=None,
        delay=1.0,
        clock=time.monotonic,
        sleeper=time.sleep,
        user_agent=None,
        max_candidates=25,
    ):
        if (
            isinstance(delay, bool)
            or not isinstance(delay, (int, float))
            or not math.isfinite(delay)
            or delay < 0
        ):
            raise ValueError("delay must be a finite non-negative number")
        if (
            isinstance(max_candidates, bool)
            or not isinstance(max_candidates, int)
            or max_candidates < 1
        ):
            raise ValueError("max_candidates must be a positive integer")

        selected_user_agent = (
            user_agent
            if user_agent is not None
            else os.environ.get("MUSICBRAINZ_USER_AGENT")
        )
        if selected_user_agent is not None and not isinstance(selected_user_agent, str):
            raise TypeError("user_agent must be a string")
        self.user_agent = (
            selected_user_agent.strip() if selected_user_agent else ""
        ) or DEFAULT_USER_AGENT

        self.session = (
            create_session(retry_total=0) if session is None else session
        )
        self._owns_session = session is None
        if self._owns_session:
            self.session.headers.update({"User-Agent": self.user_agent})
        self.cache_path = Path(
            get_musicbrainz_cache_path() if cache_path is None else cache_path
        )
        self.delay = float(delay)
        self.clock = clock
        self.sleeper = sleeper
        self.max_candidates = max_candidates
        self._last_request_start = None

    def close(self):
        """Close the internally created session, leaving supplied sessions open."""
        if self._owns_session:
            close = getattr(self.session, "close", None)
            if callable(close):
                close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        self.close()
        return False

    def _pace_request(self):
        now = self.clock()
        if self._last_request_start is not None:
            remaining = self.delay - (now - self._last_request_start)
            if remaining > 0:
                self.sleeper(remaining)
                now = self.clock()
        self._last_request_start = now

    def _retry_after(self, response):
        try:
            value = float(response.headers.get("Retry-After", ""))
        except (AttributeError, TypeError, ValueError):
            return 0.0
        return value if math.isfinite(value) and value > 0 else 0.0

    def _request_json(self, url, params, operation):
        """Get a JSON object with paced, bounded retries and sanitized errors."""
        for attempt in range(1, MAX_ATTEMPTS + 1):
            response = None
            try:
                self._pace_request()
                response = self.session.get(
                    url,
                    params=params,
                    headers={"User-Agent": self.user_agent},
                    timeout=REQUEST_TIMEOUT,
                )
                status = getattr(response, "status_code", None)
                if status in TRANSIENT_STATUSES:
                    if attempt < MAX_ATTEMPTS:
                        retry_after = self._retry_after(response)
                        if retry_after:
                            self.sleeper(retry_after)
                        continue
                    raise _MusicBrainzRequestError(
                        f"{operation} returned HTTP {status} after {MAX_ATTEMPTS} attempts."
                    )
                response.raise_for_status()
                payload = response.json()
                if not isinstance(payload, dict):
                    raise _MusicBrainzRequestError(
                        f"{operation} returned an unexpected JSON value."
                    )
                return payload
            except _MusicBrainzRequestError:
                raise
            except requests.HTTPError as exc:
                status = getattr(response, "status_code", None)
                if status in TRANSIENT_STATUSES and attempt < MAX_ATTEMPTS:
                    continue
                reason = f"HTTP {status}" if isinstance(status, int) else type(exc).__name__
                raise _MusicBrainzRequestError(
                    f"{operation} request failed ({reason})."
                ) from exc
            except requests.RequestException as exc:
                if attempt < MAX_ATTEMPTS:
                    continue
                raise _MusicBrainzRequestError(
                    f"{operation} request failed ({type(exc).__name__})."
                ) from exc
            except (TypeError, ValueError) as exc:
                raise _MusicBrainzRequestError(
                    f"{operation} returned invalid JSON."
                ) from exc
            finally:
                if response is not None:
                    close = getattr(response, "close", None)
                    if callable(close):
                        try:
                            close()
                        except Exception:
                            pass

        raise _MusicBrainzRequestError(f"{operation} exhausted its retry limit.")

    def _fingerprint(self, album, tracks):
        canonical = {
            "album": album,
            "tracks": [list(track) for track in tracks],
        }
        serialized = json.dumps(
            canonical,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        return hashlib.sha256(serialized).hexdigest()

    def _read_cache(self):
        try:
            payload = json.loads(self.cache_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, TypeError, ValueError):
            return {}
        if (
            not isinstance(payload, dict)
            or type(payload.get("version")) is not int
            or payload.get("version") != CACHE_VERSION
            or not isinstance(payload.get("entries"), dict)
        ):
            return {}
        return payload

    def _cached_match(self, fingerprint):
        entry = self._read_cache().get("entries", {}).get(fingerprint)
        if not isinstance(entry, dict) or not {
            "status",
            "release_id",
            "candidates",
            "detail",
        }.issubset(entry):
            return None
        status = entry["status"]
        release_id = entry["release_id"]
        detail = entry["detail"]
        raw_candidates = entry["candidates"]
        if (
            status not in {"matched", "missing", "ambiguous"}
            or not isinstance(release_id, str)
            or not isinstance(detail, str)
            or not isinstance(raw_candidates, list)
            or any(not isinstance(value, str) for value in raw_candidates)
        ):
            return None

        candidates = []
        for value in raw_candidates:
            candidate = _canonical_uuid(value)
            if candidate is None:
                return None
            candidates.append(candidate)
        candidates = list(_ordered_unique(candidates))

        if status == "matched":
            canonical_release_id = _canonical_uuid(release_id)
            if canonical_release_id is None or candidates:
                return None
            return ReleaseMatch(
                status="matched",
                release_id=canonical_release_id,
                detail=detail,
            )
        if release_id or (status == "missing" and candidates):
            return None
        return ReleaseMatch(
            status=status,
            candidates=tuple(candidates),
            detail=detail,
        )

    def _store_match(self, fingerprint, result):
        if result.status not in {"matched", "missing", "ambiguous"}:
            return
        if result.status == "matched" and _canonical_uuid(result.release_id) is None:
            return
        payload = self._read_cache()
        entries = dict(payload.get("entries", {}))
        entries[fingerprint] = {
            "status": result.status,
            "release_id": result.release_id,
            "candidates": list(result.candidates),
            "detail": result.detail,
        }
        try:
            atomic_write_json(
                self.cache_path,
                {"version": CACHE_VERSION, "entries": entries},
            )
        except OSError:
            # A cache must never turn a valid network result into a fabricated one.
            pass

    def _finish(self, fingerprint, result):
        self._store_match(fingerprint, result)
        return result

    def _error(self, operation, exc):
        return ReleaseMatch(status="error", detail=f"{operation}: {exc}")

    def resolve(self, album, tracks):
        """Resolve one album/track set, using cache before any HTTP request."""
        if not isinstance(album, str):
            raise TypeError("album must be a string")
        normalized_album = _normalize_album(album)
        normalized_tracks = set()
        for track in tracks:
            title = getattr(track, "title", None)
            artist = getattr(track, "artist", "")
            if not isinstance(title, str) or not isinstance(artist, str):
                raise TypeError("tracks must contain TrackIdentity-compatible values")
            normalized_tracks.add(
                (_normalize(title), _normalize_supplied_artist(artist))
            )
        normalized_tracks = tuple(sorted(normalized_tracks))
        fingerprint = self._fingerprint(normalized_album, normalized_tracks)

        cached = self._cached_match(fingerprint)
        if cached is not None:
            return cached

        if not normalized_album:
            return self._finish(
                fingerprint,
                ReleaseMatch(status="missing", detail="Album title was empty."),
            )
        if not normalized_tracks or any(not title for title, _ in normalized_tracks):
            return self._finish(
                fingerprint,
                ReleaseMatch(
                    status="missing",
                    detail="At least one non-empty supplied track title is required.",
                ),
            )

        escaped_album = album.strip().replace("\\", "\\\\").replace('"', '\\"')
        queries = list(
            {
                query.casefold(): query
                for query in (
                    f'release:"{normalized_album}"',
                    f'release:"{escaped_album}"',
                )
            }.values()
        )
        for query in queries:
            try:
                search = self._request_json(
                    SEARCH_URL,
                    {
                        "query": query,
                        "fmt": "json",
                        "limit": min(self.max_candidates, MAX_SEARCH_LIMIT),
                    },
                    "MusicBrainz release search",
                )
            except _MusicBrainzRequestError as exc:
                return self._error("MusicBrainz release search failed", exc)

            releases = search.get("releases")
            if not isinstance(releases, list):
                return ReleaseMatch(
                    status="error",
                    detail="MusicBrainz release search returned an invalid releases list.",
                )
            if releases:
                break
        if not releases:
            return self._finish(
                fingerprint,
                ReleaseMatch(
                    status="missing",
                    detail="No MusicBrainz release candidates were found.",
                ),
            )

        count = search.get("count")
        truncated = len(releases) > self.max_candidates or (
            isinstance(count, int)
            and not isinstance(count, bool)
            and count > self.max_candidates
        )
        inconclusive = truncated
        release_group_ids = set()
        for item in releases:
            if not isinstance(item, dict):
                continue
            group = item.get("release-group")
            if isinstance(group, dict):
                group_id = _canonical_uuid(group.get("id"))
                if group_id is not None:
                    release_group_ids.add(group_id)

        candidate_ids = []
        seen_candidates = set()
        for item in releases[: self.max_candidates]:
            if not isinstance(item, dict):
                inconclusive = True
                continue
            candidate_id = _canonical_uuid(item.get("id"))
            if candidate_id is None or candidate_id in release_group_ids:
                inconclusive = True
                continue
            if candidate_id in seen_candidates:
                continue
            seen_candidates.add(candidate_id)
            search_title = item.get("title")
            if (
                isinstance(search_title, str)
                and _normalize_album(search_title)
                and _normalize_album(search_title) != normalized_album
            ):
                continue
            candidate_ids.append(candidate_id)

        plausible_ids = []
        unresolved_ids = []
        for candidate_id in candidate_ids:
            try:
                detail = self._request_json(
                    DETAIL_URL.format(release_id=candidate_id),
                    {"inc": "artist-credits+recordings", "fmt": "json"},
                    f"MusicBrainz release detail {candidate_id}",
                )
            except _MusicBrainzRequestError as exc:
                return self._error("MusicBrainz release detail failed", exc)
            state, _ = _evaluate_release(
                detail,
                candidate_id,
                normalized_album,
                normalized_tracks,
            )
            if state == "plausible":
                plausible_ids.append(candidate_id)
            elif state == "inconclusive":
                unresolved_ids.append(candidate_id)

        if unresolved_ids:
            inconclusive = True

        if len(plausible_ids) == 1 and not inconclusive:
            release_id = _canonical_uuid(plausible_ids[0])
            if release_id is None:
                return ReleaseMatch(
                    status="error",
                    detail="MusicBrainz returned an invalid release UUID.",
                )
            return self._finish(
                fingerprint,
                ReleaseMatch(
                    status="matched",
                    release_id=release_id,
                    detail="Exact release title, artist, and track evidence matched.",
                ),
            )

        if len(plausible_ids) > 1:
            candidates = _ordered_unique(plausible_ids + unresolved_ids)
            return self._finish(
                fingerprint,
                ReleaseMatch(
                    status="ambiguous",
                    candidates=candidates,
                    detail="Multiple releases satisfied the title, artist, and track evidence.",
                ),
            )

        if inconclusive:
            if plausible_ids:
                candidates = plausible_ids + unresolved_ids
                if truncated:
                    candidates += candidate_ids
                detail = "One release matched, but other candidates were inconclusive."
            else:
                candidates = unresolved_ids
                if truncated:
                    candidates += candidate_ids
                detail = "No confident match; the release candidate set was inconclusive."
            return self._finish(
                fingerprint,
                ReleaseMatch(
                    status="ambiguous",
                    candidates=_ordered_unique(candidates),
                    detail=detail,
                ),
            )

        return self._finish(
            fingerprint,
            ReleaseMatch(
                status="missing",
                detail="No release satisfied the exact title, artist, and track evidence.",
            ),
        )
