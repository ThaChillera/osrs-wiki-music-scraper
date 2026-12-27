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
from types import MappingProxyType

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
CACHE_VERSION = 6
MAX_SEARCH_LIMIT = 100

# Reviewed wiki-to-MusicBrainz spelling variants. These are deliberately
# one-directional and specific; unrelated titles are never fuzzy-matched.
TRACK_TITLE_ALIASES = {
    "castle wars": ("castlewars",),
    "kourend the magnificent": ("kourend the magnificient",),
    "attack 2": ("attack ii",),
    "the pharaoh": ("the pharoh",),
    "whispering wind": ("whispering winds",),
    "the militia": ("the miltia",),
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
    source_key: str = ""


@dataclass(frozen=True)
class TrackPosition:
    """Validated MusicBrainz position data for one supplied source track.

    ``track_number`` comes from MusicBrainz's ``track.number`` when present,
    with the numeric ``track.position`` as an explicit fallback. ``disc_number``
    is populated only for an unambiguous multi-medium release; the original
    ``medium_position`` is retained in either case.
    """

    source_key: str
    medium_position: int
    track_position: int
    track_number: str
    track_id: str
    recording_id: str
    disc_number: int | None = None

    def __post_init__(self):
        if not isinstance(self.source_key, str) or not self.source_key.strip():
            raise ValueError("position source_key must be a non-empty string")
        for field_name in ("medium_position", "track_position"):
            value = getattr(self, field_name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise ValueError(f"position {field_name} must be a positive integer")
        if not isinstance(self.track_number, str) or not self.track_number.strip():
            raise ValueError("position track_number must be a non-empty string")
        if _canonical_uuid(self.track_id) != self.track_id:
            raise ValueError("position track_id must be a canonical UUID")
        if _canonical_uuid(self.recording_id) != self.recording_id:
            raise ValueError("position recording_id must be a canonical UUID")
        if self.disc_number is not None and (
            isinstance(self.disc_number, bool)
            or not isinstance(self.disc_number, int)
            or self.disc_number < 1
            or self.disc_number != self.medium_position
        ):
            raise ValueError("position disc_number must match medium_position or be None")


class PositionCollection(tuple):
    """An immutable tuple of positions with optional source-key lookup.

    Integer indexing and iteration retain normal tuple behavior. String indexing,
    ``get``, ``keys``, ``values``, and ``items`` provide keyed access without a
    mutable dictionary. Source keys are unique by construction.
    """

    __slots__ = ()

    def __new__(cls, records=()):
        if isinstance(records, cls):
            return records
        records = tuple(records)
        seen = set()
        for record in records:
            if not isinstance(record, TrackPosition):
                raise TypeError("positions must contain TrackPosition values")
            if record.source_key in seen:
                raise ValueError("position source_key values must be unique")
            seen.add(record.source_key)
        return tuple.__new__(cls, records)

    def __getitem__(self, key):
        if isinstance(key, str):
            for record in tuple.__iter__(self):
                if record.source_key == key:
                    return record
            raise KeyError(key)
        return tuple.__getitem__(self, key)

    def __contains__(self, value):
        if isinstance(value, str):
            return any(record.source_key == value for record in tuple.__iter__(self))
        return tuple.__contains__(self, value)

    def get(self, source_key, default=None):
        try:
            return self[source_key]
        except KeyError:
            return default

    def keys(self):
        return tuple(record.source_key for record in tuple.__iter__(self))

    def values(self):
        return tuple(tuple.__iter__(self))

    def items(self):
        return tuple((record.source_key, record) for record in tuple.__iter__(self))


@dataclass(frozen=True)
class ReleaseMatch:
    status: str
    release_id: str = ""
    candidates: tuple[str, ...] = ()
    detail: str = ""
    positions: tuple[TrackPosition, ...] = ()

    def __post_init__(self):
        object.__setattr__(self, "positions", PositionCollection(self.positions))

    @property
    def positions_by_source_key(self):
        """Return an immutable mapping view keyed by stable source key."""
        return MappingProxyType(
            {position.source_key: position for position in self.positions}
        )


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


def _valid_position(value):
    return not isinstance(value, bool) and isinstance(value, int) and value >= 1


@dataclass(frozen=True)
class _CandidateTrack:
    title: str
    recording_credit: tuple
    track_credit: tuple
    medium_position: object
    track_position: object
    number: object
    track_id: object
    recording_id: object


@dataclass(frozen=True)
class _ReleaseEvaluation:
    state: str
    detail: str = ""
    positions: tuple[TrackPosition, ...] = ()
    warnings: tuple[str, ...] = ()


def _coerce_evaluation_tracks(tracks):
    """Accept normalized pairs from old callers and source-aware triples."""
    coerced = []
    for track in tracks:
        if not isinstance(track, (tuple, list)) or len(track) not in {2, 3}:
            raise TypeError("normalized tracks must be pairs or triples")
        title, artist = track[:2]
        source_key = track[2] if len(track) == 3 else ""
        coerced.append((title, artist, source_key))
    return tuple(coerced)


def _build_track_position(candidate, source_key, disc_number):
    """Build a complete position without inferring missing MusicBrainz data."""
    problems = []
    medium_position = candidate.medium_position
    track_position = candidate.track_position
    if not _valid_position(medium_position):
        problems.append("medium position")
    if not _valid_position(track_position):
        problems.append("track position")

    if isinstance(candidate.number, str) and candidate.number.strip():
        track_number = candidate.number.strip()
    elif _valid_position(track_position):
        track_number = str(track_position)
    else:
        track_number = ""
        problems.append("track number")

    track_id = _canonical_uuid(candidate.track_id)
    if track_id is None:
        problems.append("track ID")
    recording_id = _canonical_uuid(candidate.recording_id)
    if recording_id is None:
        problems.append("recording ID")

    if problems:
        return None, ", ".join(dict.fromkeys(problems))
    return (
        TrackPosition(
            source_key=source_key,
            medium_position=medium_position,
            track_position=track_position,
            track_number=track_number,
            track_id=track_id,
            recording_id=recording_id,
            disc_number=disc_number,
        ),
        "",
    )


def _evaluate_release_details(detail, release_id, album, tracks):
    """Evaluate a fetched detail and derive only one-to-one track positions."""
    detail_id = _canonical_uuid(detail.get("id"))
    release_group = detail.get("release-group")
    group_id = (
        _canonical_uuid(release_group.get("id"))
        if isinstance(release_group, dict)
        else None
    )
    if detail_id != release_id or group_id == release_id:
        return _ReleaseEvaluation(
            "inconclusive",
            "Release detail did not confirm the requested release UUID.",
        )

    title = detail.get("title")
    if not isinstance(title, str) or not _normalize(title):
        return _ReleaseEvaluation(
            "inconclusive", "Release detail had no usable title."
        )
    if album is not None and _normalize_album(title) != album:
        return _ReleaseEvaluation(
            "rejected", "Release title did not exactly match after normalization."
        )

    media = detail.get("media")
    if not isinstance(media, list):
        return _ReleaseEvaluation(
            "inconclusive", "Release detail had no usable media track listing."
        )

    supplied_tracks = _coerce_evaluation_tracks(tracks)
    release_credit = _artist_credit(detail.get("artist-credit"))
    candidate_tracks = []
    malformed_listing = False
    medium_positions = []
    for medium in media:
        if not isinstance(medium, dict):
            malformed_listing = True
            medium_positions.append(None)
            continue
        medium_positions.append(medium.get("position"))
        if not isinstance(medium.get("tracks"), list):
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
                _CandidateTrack(
                    title=_normalize(track_title),
                    recording_credit=recording_credit,
                    track_credit=_artist_credit(track.get("artist-credit")),
                    medium_position=medium.get("position"),
                    track_position=track.get("position"),
                    number=track.get("number"),
                    track_id=track.get("id"),
                    recording_id=(
                        recording.get("id") if isinstance(recording, dict) else None
                    ),
                )
            )

    if not candidate_tracks:
        if malformed_listing:
            return _ReleaseEvaluation(
                "inconclusive", "Release detail contained a malformed track listing."
            )
        return _ReleaseEvaluation("rejected", "Release detail contained no tracks.")

    matched_indices = []
    for supplied_title, supplied_artist, _ in supplied_tracks:
        # Positions are assigned by title alone. Artist evidence is used only
        # to establish an automated release match, never to select a track number.
        indices = [
            index
            for index, candidate in enumerate(candidate_tracks)
            if _titles_match(supplied_title, candidate.title)
        ]
        if album is not None:
            evidence_indices = []
            for index in indices:
                candidate = candidate_tracks[index]
                credits = (
                    candidate.recording_credit,
                    candidate.track_credit,
                    release_credit,
                )
                if any(
                    _credit_matches(supplied_artist, credit) for credit in credits
                ):
                    evidence_indices.append(index)
            if not evidence_indices:
                if malformed_listing:
                    return _ReleaseEvaluation(
                        "inconclusive", "Release track listing was incomplete."
                    )
                return _ReleaseEvaluation(
                    "rejected", "A supplied track title or artist was not evidenced."
                )
        elif not indices and malformed_listing:
            return _ReleaseEvaluation(
                "inconclusive", "Release track listing was incomplete."
            )
        # A reviewed manual release remains useful for other tracks when one
        # supplied title is absent. Omit only that song's position.
        matched_indices.append(indices)

    if malformed_listing:
        return _ReleaseEvaluation(
            "inconclusive", "Release detail contained a malformed track listing."
        )
    if (
        album is None
        and matched_indices
        and all(not indices for indices in matched_indices)
    ):
        return _ReleaseEvaluation(
            "rejected", "A supplied track title was not evidenced."
        )

    reverse_counts = {}
    for indices in matched_indices:
        for index in indices:
            reverse_counts[index] = reverse_counts.get(index, 0) + 1
    source_key_counts = {}
    for _, _, source_key in supplied_tracks:
        if source_key:
            source_key_counts[source_key] = source_key_counts.get(source_key, 0) + 1

    valid_medium_positions = [
        value for value in medium_positions if _valid_position(value)
    ]
    multiple_media = len(media) > 1
    disc_numbers_unambiguous = (
        multiple_media
        and len(valid_medium_positions) == len(media)
        and len(set(valid_medium_positions)) == len(media)
    )

    warnings = []
    for source_key, count in sorted(source_key_counts.items()):
        if count > 1:
            warnings.append(
                f"Track positions omitted for duplicate source_key {source_key!r}."
            )

    positions = []
    disc_warning_needed = False
    for (supplied_title, _, source_key), indices in zip(
        supplied_tracks, matched_indices
    ):
        label = (
            f"source_key {source_key!r}"
            if source_key
            else f"track {supplied_title!r}"
        )
        if not indices:
            warnings.append(
                f"Track position omitted for {label}: "
                "no title evidence matched."
            )
            continue
        one_to_one = len(indices) == 1 and reverse_counts.get(indices[0]) == 1
        if not one_to_one:
            warnings.append(
                f"Track position omitted for {label}: "
                "title matching was not one-to-one."
            )
            continue
        if not source_key or source_key_counts.get(source_key, 0) != 1:
            continue

        candidate = candidate_tracks[indices[0]]
        disc_number = (
            candidate.medium_position if disc_numbers_unambiguous else None
        )
        position, problem = _build_track_position(candidate, source_key, disc_number)
        if position is None:
            warnings.append(
                f"Track position omitted for source_key {source_key!r}: "
                f"invalid or missing {problem}."
            )
            continue
        if multiple_media and not disc_numbers_unambiguous:
            disc_warning_needed = True
        positions.append(position)

    if disc_warning_needed:
        warnings.append(
            "Disc numbers omitted because medium positions were missing, "
            "invalid, or duplicated."
        )

    return _ReleaseEvaluation(
        "plausible",
        positions=tuple(sorted(positions, key=lambda position: position.source_key)),
        warnings=tuple(warnings),
    )


def _evaluate_release(detail, release_id, album, tracks):
    """Classify one detail response as plausible, rejected, or inconclusive."""
    evaluation = _evaluate_release_details(detail, release_id, album, tracks)
    return evaluation.state, evaluation.detail


def _position_detail(base, evaluation):
    if not evaluation.warnings:
        return base
    return " ".join((base, *evaluation.warnings))


def _ordered_unique(values):
    return tuple(dict.fromkeys(value for value in values if value))


def _normalize_track_identities(tracks):
    normalized_tracks = set()
    for track in tracks:
        title = getattr(track, "title", None)
        artist = getattr(track, "artist", "")
        source_key = getattr(track, "source_key", "")
        if (
            not isinstance(title, str)
            or not isinstance(artist, str)
            or not isinstance(source_key, str)
        ):
            raise TypeError("tracks must contain TrackIdentity-compatible values")
        if source_key and not source_key.strip():
            raise ValueError("source_key must be empty or contain non-whitespace")
        normalized_tracks.add(
            (_normalize(title), _normalize_supplied_artist(artist), source_key)
        )
    return tuple(sorted(normalized_tracks))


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

    def _fingerprint(self, album, tracks, release_id=None):
        canonical = {
            "tracks": [list(track) for track in tracks],
        }
        if release_id is None:
            canonical["album"] = album
        else:
            canonical["release_id"] = release_id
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

    def _cached_positions(self, raw_positions, source_keys):
        if not isinstance(raw_positions, list):
            return None
        required = {
            "source_key",
            "medium_position",
            "track_position",
            "track_number",
            "track_id",
            "recording_id",
            "disc_number",
        }
        positions = []
        for item in raw_positions:
            if not isinstance(item, dict) or not required.issubset(item):
                return None
            try:
                position = TrackPosition(
                    source_key=item["source_key"],
                    medium_position=item["medium_position"],
                    track_position=item["track_position"],
                    track_number=item["track_number"],
                    track_id=item["track_id"],
                    recording_id=item["recording_id"],
                    disc_number=item["disc_number"],
                )
            except (TypeError, ValueError):
                return None
            if source_keys is not None and position.source_key not in source_keys:
                return None
            positions.append(position)
        try:
            return PositionCollection(positions)
        except (TypeError, ValueError):
            return None

    def _cached_match(self, fingerprint, source_keys=None):
        entry = self._read_cache().get("entries", {}).get(fingerprint)
        if not isinstance(entry, dict) or not {
            "status",
            "release_id",
            "candidates",
            "detail",
            "positions",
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

        positions = self._cached_positions(entry["positions"], source_keys)
        if positions is None or (status != "matched" and positions):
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
                positions=positions,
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
            "positions": [
                {
                    "source_key": position.source_key,
                    "medium_position": position.medium_position,
                    "track_position": position.track_position,
                    "track_number": position.track_number,
                    "track_id": position.track_id,
                    "recording_id": position.recording_id,
                    "disc_number": position.disc_number,
                }
                for position in result.positions
            ],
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
        normalized_tracks = _normalize_track_identities(tracks)
        fingerprint = self._fingerprint(normalized_album, normalized_tracks)
        source_keys = {source_key for _, _, source_key in normalized_tracks if source_key}

        cached = self._cached_match(fingerprint, source_keys)
        if cached is not None:
            return cached

        if not normalized_album:
            return self._finish(
                fingerprint,
                ReleaseMatch(status="missing", detail="Album title was empty."),
            )
        if not normalized_tracks or any(
            not title for title, _, _ in normalized_tracks
        ):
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
        plausible_evaluations = {}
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
            evaluation = _evaluate_release_details(
                detail,
                candidate_id,
                normalized_album,
                normalized_tracks,
            )
            if evaluation.state == "plausible":
                plausible_ids.append(candidate_id)
                plausible_evaluations[candidate_id] = evaluation
            elif evaluation.state == "inconclusive":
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
            evaluation = plausible_evaluations[release_id]
            return self._finish(
                fingerprint,
                ReleaseMatch(
                    status="matched",
                    release_id=release_id,
                    detail=_position_detail(
                        "Exact release title, artist, and track evidence matched.",
                        evaluation,
                    ),
                    positions=evaluation.positions,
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

    def lookup_release(self, release_id, tracks):
        """Look up a known release and source-keyed positions for manual overrides.

        This uses the same owned proxy-enforcing session, request pacing, retry
        handling, and persistent cache as :meth:`resolve`. Unlike album resolution,
        it fetches only the supplied release detail and does not perform a search.
        """
        if not isinstance(release_id, str):
            raise TypeError("release_id must be a string")
        canonical_release_id = _canonical_uuid(release_id)
        if canonical_release_id is None:
            raise ValueError("release_id must be a hyphenated MusicBrainz UUID")

        normalized_tracks = _normalize_track_identities(tracks)
        fingerprint = self._fingerprint(
            None, normalized_tracks, release_id=canonical_release_id
        )
        source_keys = {source_key for _, _, source_key in normalized_tracks if source_key}
        cached = self._cached_match(fingerprint, source_keys)
        if cached is not None:
            return cached

        if not normalized_tracks or any(
            not title for title, _, _ in normalized_tracks
        ):
            return self._finish(
                fingerprint,
                ReleaseMatch(
                    status="missing",
                    detail="At least one non-empty supplied track title is required.",
                ),
            )

        try:
            detail = self._request_json(
                DETAIL_URL.format(release_id=canonical_release_id),
                {"inc": "artist-credits+recordings", "fmt": "json"},
                f"MusicBrainz release detail {canonical_release_id}",
            )
        except _MusicBrainzRequestError as exc:
            return self._error("MusicBrainz release detail failed", exc)

        evaluation = _evaluate_release_details(
            detail,
            canonical_release_id,
            None,
            normalized_tracks,
        )
        if evaluation.state == "plausible":
            result = ReleaseMatch(
                status="matched",
                release_id=canonical_release_id,
                detail=_position_detail(
                    "Release UUID and supplied track title evidence matched.",
                    evaluation,
                ),
                positions=evaluation.positions,
            )
        elif evaluation.state == "inconclusive":
            result = ReleaseMatch(
                status="ambiguous",
                candidates=(canonical_release_id,),
                detail=evaluation.detail,
            )
        else:
            result = ReleaseMatch(status="missing", detail=evaluation.detail)
        return self._finish(fingerprint, result)

    def lookup_release_positions(self, release_id, tracks):
        """Compatibility name for :meth:`lookup_release`."""
        return self.lookup_release(release_id, tracks)
