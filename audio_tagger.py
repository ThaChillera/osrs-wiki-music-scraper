"""Verify and atomically update managed comments in Ogg Vorbis files."""

import hashlib
import os
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Mapping

from mutagen.oggvorbis import OggVorbis

from errors import DownloadError

MANAGED_COMMENT = "OSRS_WIKI_MANAGED"
MANAGED_VERSION_COMMENT = "OSRS_WIKI_MANAGED_VERSION"
MANAGED_FORMAT_VERSION = "2"
SOURCE_SHA1_COMMENT = "OSRS_WIKI_SOURCE_SHA1"
STANDARD_COMMENT_KEYS = (
    "TITLE",
    "ARTIST",
    "ALBUM",
    "MUSICBRAINZ_ALBUMID",
    "TRACKNUMBER",
    "DISCNUMBER",
)

MANAGED_COMMENT_KEYS = STANDARD_COMMENT_KEYS + (
    MANAGED_COMMENT,
    MANAGED_VERSION_COMMENT,
    SOURCE_SHA1_COMMENT,
)
_MANAGED_PREFIX = "OSRS_WIKI_"


class TaggingError(DownloadError):
    """Raised when Ogg Vorbis tags cannot be read, written, or verified."""


def _is_managed_key(key):
    normalized = key.upper()
    return normalized in STANDARD_COMMENT_KEYS or normalized.startswith(
        _MANAGED_PREFIX
    )


def _normalise_expected(expected):
    """Return canonical managed values as tuples; ignore unmanaged keys."""
    if not isinstance(expected, Mapping):
        raise TaggingError("Expected tags must be a mapping.")

    normalized = {}
    seen = set()
    for key, value in expected.items():
        if not isinstance(key, str):
            raise TaggingError("Expected tag keys must be strings.")
        key = key.upper()
        if not _is_managed_key(key):
            continue
        if key in seen:
            raise TaggingError(f"Duplicate expected tag key: {key}")
        seen.add(key)

        if isinstance(value, (list, tuple)):
            if key != "MUSICBRAINZ_ALBUMID":
                raise TaggingError(f"Multiple values are not supported for {key}.")
            values = tuple(value)
        elif isinstance(value, str):
            values = (value,) if value else ()
        else:
            raise TaggingError("Expected tag values must be strings or ID sequences.")
        if any(not isinstance(item, str) for item in values):
            raise TaggingError("Expected tag values must be strings.")
        if values:
            normalized[key] = values
    return normalized


@dataclass(frozen=True)
class TagState:
    """An immutable snapshot of managed Vorbis comments, including duplicates."""

    values: Mapping[str, tuple[str, ...]]

    def __post_init__(self):
        normalized = {key: () for key in MANAGED_COMMENT_KEYS}
        for key, comment_values in self.values.items():
            if not isinstance(key, str):
                raise TypeError("Tag keys must be strings.")
            key = key.upper()
            if not _is_managed_key(key):
                continue
            if isinstance(comment_values, str):
                comment_values = (comment_values,)
            values = tuple(comment_values)
            if not all(isinstance(value, str) for value in values):
                raise TypeError("Tag values must be strings.")
            normalized[key] = normalized.get(key, ()) + values
        object.__setattr__(self, "values", MappingProxyType(normalized))

    @property
    def managed(self) -> bool:
        return bool(self.values.get(MANAGED_COMMENT, ()))

    @property
    def format_version(self) -> str:
        values = self.values.get(MANAGED_VERSION_COMMENT, ())
        return values[0] if values else ""

    @property
    def source_sha1(self) -> str:
        values = self.values.get(SOURCE_SHA1_COMMENT, ())
        return values[0] if values else ""


def build_comments(
    title="",
    artist="",
    album="",
    musicbrainz_albumid="",
    source_sha1="",
    track_number="",
    disc_number="",
) -> dict:
    """Build managed comments without inventing missing metadata values."""
    comments = {
        MANAGED_COMMENT: MANAGED_FORMAT_VERSION,
        MANAGED_VERSION_COMMENT: MANAGED_FORMAT_VERSION,
    }
    for key, value in (
        ("TITLE", title),
        ("ARTIST", artist),
        ("ALBUM", album),
        ("TRACKNUMBER", track_number),
        ("DISCNUMBER", disc_number),
        (SOURCE_SHA1_COMMENT, source_sha1),
    ):
        if value:
            comments[key] = value

    if isinstance(musicbrainz_albumid, (list, tuple)):
        release_ids = tuple(musicbrainz_albumid)
    elif isinstance(musicbrainz_albumid, str):
        release_ids = (musicbrainz_albumid,) if musicbrainz_albumid else ()
    else:
        raise TaggingError("MusicBrainz release IDs must be a string or sequence.")
    if any(not isinstance(value, str) or not value for value in release_ids):
        raise TaggingError("MusicBrainz release IDs must be nonempty strings.")
    if len(set(release_ids)) != len(release_ids):
        raise TaggingError("Duplicate MusicBrainz release IDs are not allowed.")
    if len(release_ids) == 1:
        comments["MUSICBRAINZ_ALBUMID"] = release_ids[0]
    elif release_ids:
        comments["MUSICBRAINZ_ALBUMID"] = release_ids
    return comments


def _open_ogg(path):
    try:
        audio = OggVorbis(path)
    except Exception as exc:
        raise TaggingError(f"Could not read Ogg Vorbis file {path}: {exc}") from exc
    if audio.tags is None:
        raise TaggingError(f"Ogg Vorbis file has no comment header: {path}")
    return audio


def inspect_tags(path) -> TagState:
    """Read managed comments, accepting legacy files with none of them."""
    audio = _open_ogg(path)
    values = {}
    try:
        for key, comment_values in audio.tags.items():
            normalized = key.upper()
            if _is_managed_key(normalized):
                values.setdefault(normalized, []).extend(comment_values)
    except Exception as exc:
        raise TaggingError(f"Could not inspect Ogg Vorbis tags in {path}: {exc}") from exc
    return TagState(values)


def _state_matches(state, expected):
    for key in set(state.values) | set(expected):
        expected_values = expected.get(key, ())
        if state.values.get(key, ()) != expected_values:
            return False
    return True


def tags_are_current(path, expected: Mapping[str, str]) -> bool:
    """Return whether all managed values exactly match, ignoring other tags."""
    expected_values = _normalise_expected(expected)
    return _state_matches(inspect_tags(path), expected_values)


def write_tags_verified(path, expected: Mapping[str, str]) -> None:
    """Write managed comments, preserving unmanaged comments, then verify."""
    expected_values = _normalise_expected(expected)
    audio = _open_ogg(path)
    try:
        for key in list(audio.tags.keys()):
            if _is_managed_key(key):
                del audio.tags[key]
        for key, values in expected_values.items():
            audio.tags[key] = values[0] if len(values) == 1 else list(values)
        audio.save()
    except Exception as exc:
        raise TaggingError(f"Could not write Ogg Vorbis tags to {path}: {exc}") from exc

    if not _state_matches(inspect_tags(path), expected_values):
        raise TaggingError(f"Ogg Vorbis tag verification failed for {path}")


def atomic_tag_file(path, expected: Mapping[str, str]) -> None:
    """Tag a same-directory copy and replace the original only after success."""
    path = Path(path)
    temporary_path = None
    try:
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=f".{path.name}.", suffix=".tmp.ogg", dir=path.parent
        )
        temporary_path = Path(temporary_name)
        os.close(descriptor)
        shutil.copyfile(path, temporary_path)
        write_tags_verified(temporary_path, expected)
        shutil.copymode(path, temporary_path)
        os.replace(temporary_path, path)
        temporary_path = None
    except Exception as exc:
        cleanup_error = None
        if temporary_path is not None:
            try:
                temporary_path.unlink()
            except FileNotFoundError:
                pass
            except OSError as error:
                cleanup_error = error
        if cleanup_error is not None:
            raise TaggingError(
                f"Tagging failed for {path}; temporary file cleanup also failed: "
                f"{cleanup_error}"
            ) from exc
        if isinstance(exc, TaggingError):
            raise
        raise TaggingError(f"Could not atomically tag {path}: {exc}") from exc


def sha1_file(path) -> str:
    """Return a file's SHA-1 digest without loading it all into memory."""
    digest = hashlib.sha1()
    with open(path, "rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()
