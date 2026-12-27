"""Safe Jellyfin album layout, playlist, and managed-output manifest planning."""

import json
import re
import unicodedata
from dataclasses import dataclass, replace
from pathlib import Path, PurePosixPath, PureWindowsPath

from audio_metadata import AudioFile
from audio_tagger import inspect_tags, sha1_file
from cache import atomic_write_json, atomic_write_text
from errors import DownloadError
from project_paths import get_output_manifest_path

UNCATEGORIZED_ALBUM = "RuneScape: Uncategorized"
PLAYLIST_FILENAME = "All OSRS Music.m3u8"
LEGACY_MANIFEST_FILENAME = ".osrs-wiki-manifest.json"
MANIFEST_VERSION = 2
LEGACY_MANIFEST_VERSION = 1
MAX_ALBUM_DIRECTORY_BYTES = 120
_UNSAFE_ALBUM_CHARACTERS = frozenset('<>:"/\\|?*')
_WINDOWS_RESERVED_NAMES = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{number}" for number in range(1, 10)),
        *(f"LPT{number}" for number in range(1, 10)),
    }
)


def _path_key(value):
    """Return a canonical case-insensitive key for cross-platform comparisons."""
    return unicodedata.normalize("NFC", value).casefold()


@dataclass(frozen=True)
class PlannedDestination:
    """One real output file for a source, specific to one effective album."""

    source_key: str
    audio: AudioFile
    effective_album: str
    directory_name: str
    relative_path: Path
    primary: bool


@dataclass(frozen=True)
class PlannedSource:
    """All album-specific destinations for one distinct source recording."""

    source_key: str
    audio: AudioFile
    destinations: tuple[PlannedDestination, ...]


@dataclass(frozen=True)
class OutputLayout:
    sources: tuple[PlannedSource, ...]
    album_directories: tuple[str, ...]

    @property
    def destinations(self):
        return tuple(
            destination
            for source in self.sources
            for destination in source.destinations
        )

    def playlist_paths(self):
        """Return one primary path per source in final-title alphabetical order."""
        primary = [
            destination
            for destination in self.destinations
            if destination.primary
        ]
        primary.sort(
            key=lambda destination: (
                unicodedata.normalize("NFC", destination.audio.title).casefold(),
                destination.audio.title,
                destination.source_key,
            )
        )
        return tuple(
            destination.relative_path.as_posix() for destination in primary
        )


def _truncate_utf8(value, maximum_bytes):
    encoded = value.encode("utf-8")
    if len(encoded) <= maximum_bytes:
        return value
    truncated = encoded[:maximum_bytes].decode("utf-8", errors="ignore")
    return truncated.rstrip(" .")


def sanitize_album_directory(album):
    """Return one safe, deterministic path component without changing ALBUM tags."""
    if not isinstance(album, str) or not album.strip():
        raise DownloadError("Cannot create an album directory from an empty title.")
    normalized = unicodedata.normalize("NFC", album.strip())
    safe = "".join(
        "-"
        if character in _UNSAFE_ALBUM_CHARACTERS or ord(character) < 32
        else character
        for character in normalized
    )
    safe = re.sub(r"-+", "-", safe).strip(" .")
    if safe.startswith("#"):
        # An M3U line beginning with '#' is a directive, not an audio path.
        safe = "-" + safe[1:]
    if not safe or safe in {".", ".."}:
        raise DownloadError(f"Album title has no safe directory name: {album!r}")
    if safe.split(".", 1)[0].upper() in _WINDOWS_RESERVED_NAMES:
        safe = "-" + safe
    safe = _truncate_utf8(safe, MAX_ALBUM_DIRECTORY_BYTES)
    if (
        not safe
        or safe in {".", ".."}
        or "/" in safe
        or "\\" in safe
        or "\x00" in safe
        or safe.endswith((" ", "."))
    ):
        raise DownloadError(f"Album title has no safe directory name: {album!r}")
    return safe


def _validate_filename(filename):
    if (
        not isinstance(filename, str)
        or PurePosixPath(filename).suffix.lower() != ".ogg"
        or filename in {"", ".", ".."}
        or "/" in filename
        or "\\" in filename
        or "\x00" in filename
        or any(ord(character) < 32 for character in filename)
        or filename.endswith((" ", "."))
    ):
        raise DownloadError(f"Unsafe output audio filename: {filename!r}")


def _position_at(values, index):
    return values[index] if index < len(values) else ""


def _release_id_at(audio, albums, index):
    release_ids = audio.musicbrainz_albumids or (
        (audio.musicbrainz_albumid,) if audio.musicbrainz_albumid else ()
    )
    if not release_ids:
        return ""
    if len(release_ids) != len(albums):
        raise DownloadError(
            f"{audio.filename}: release IDs do not align with explicit albums; "
            "refusing to guess an album assignment."
        )
    return release_ids[index]


def _destination_audio(audio, albums, effective_album, index):
    explicit = bool(albums)
    release_id = _release_id_at(audio, albums, index) if explicit else ""
    track_number = _position_at(audio.track_numbers, index) if explicit else ""
    disc_number = _position_at(audio.disc_numbers, index) if explicit else ""
    album = effective_album if explicit else ""
    return replace(
        audio,
        album=album,
        albums=(album,) if explicit else (),
        musicbrainz_albumid=release_id,
        musicbrainz_albumids=(release_id,) if release_id else (),
        track_numbers=(track_number,) if track_number else (),
        disc_numbers=(disc_number,) if disc_number else (),
    )


def plan_output_layout(audio_files):
    """Plan independent album copies and detect every path collision up front."""
    sources = []
    seen_sources = set()
    album_names = {}
    directory_identities = {}
    path_identities = {}

    for audio in audio_files:
        _validate_filename(audio.filename)
        if audio.filename in seen_sources:
            raise DownloadError(f"Duplicate source filename: {audio.filename}")
        seen_sources.add(audio.filename)
        albums = tuple(audio.albums) if audio.albums else ((audio.album,) if audio.album else ())
        effective_albums = albums or (UNCATEGORIZED_ALBUM,)
        destinations = []

        for index, effective_album in enumerate(effective_albums):
            reserved_names = {PLAYLIST_FILENAME.casefold(), LEGACY_MANIFEST_FILENAME.casefold()}
            if effective_album.strip().casefold() in reserved_names:
                raise DownloadError(
                    f"Album name conflicts with a root output artifact: {effective_album!r}"
                )
            directory = sanitize_album_directory(effective_album)
            if directory.casefold() in reserved_names:
                raise DownloadError(
                    f"Album directory conflicts with a root output artifact: {directory!r}"
                )
            directory_key = _path_key(directory)
            previous_album = directory_identities.setdefault(directory_key, effective_album)
            if previous_album != effective_album:
                raise DownloadError(
                    "Album directory collision between "
                    f"{previous_album!r} and {effective_album!r}: {directory!r}"
                )
            album_names[effective_album] = directory
            relative_path = Path(directory) / audio.filename
            path_key = _path_key(relative_path.as_posix())
            previous_path = path_identities.setdefault(path_key, audio.filename)
            if previous_path != audio.filename or any(
                destination.relative_path == relative_path
                for destination in destinations
            ):
                raise DownloadError(f"Output path collision: {relative_path}")

            destination_audio = _destination_audio(
                audio, albums, effective_album, index
            )
            destinations.append(
                PlannedDestination(
                    source_key=audio.filename,
                    audio=destination_audio,
                    effective_album=effective_album,
                    directory_name=directory,
                    relative_path=relative_path,
                    primary=index == 0,
                )
            )

        sources.append(
            PlannedSource(
                source_key=audio.filename,
                audio=audio,
                destinations=tuple(destinations),
            )
        )

    directories = tuple(
        sorted(album_names.values(), key=lambda value: (value.casefold(), value))
    )
    return OutputLayout(sources=tuple(sources), album_directories=directories)


def write_playlist(output_dir, layout):
    """Atomically write UTF-8 relative paths, sorted by final TITLE."""
    output_dir = Path(output_dir)
    paths = layout.playlist_paths()
    text = "".join(f"{path}\n" for path in paths)
    atomic_write_text(output_dir / PLAYLIST_FILENAME, text)
    return len(paths)


def _manifest_entry(output_dir, destination):
    path = output_dir / destination.relative_path
    return {
        "source": destination.source_key,
        "path": destination.relative_path.as_posix(),
        "source_sha1": destination.audio.remote_sha1,
        "content_sha1": sha1_file(path),
    }


def _manifest_locations(output_dir, manifest_path=None):
    output_dir = Path(output_dir)
    cache_path = (
        get_output_manifest_path(output_dir)
        if manifest_path is None
        else Path(manifest_path)
    )
    return cache_path, output_dir / LEGACY_MANIFEST_FILENAME


def write_manifest(output_dir, layout, manifest_path=None):
    """Atomically cache content hashes and remove any legacy root manifest."""
    output_dir = Path(output_dir)
    entries = [
        _manifest_entry(output_dir, destination)
        for destination in layout.destinations
    ]
    cache_path, legacy_path = _manifest_locations(output_dir, manifest_path)
    atomic_write_json(
        cache_path,
        {
            "version": MANIFEST_VERSION,
            "output_root": str(output_dir.resolve()),
            "files": entries,
        },
    )
    if legacy_path.exists():
        try:
            legacy_path.unlink()
        except OSError as exc:
            raise DownloadError(
                f"Cache manifest was written to {cache_path}, but the legacy "
                f"root manifest {legacy_path} could not be removed."
            ) from exc
    return len(entries)


def _read_manifest(output_dir, manifest_path=None):
    output_dir = Path(output_dir)
    cache_path, legacy_path = _manifest_locations(output_dir, manifest_path)
    path = cache_path
    legacy = False
    if not path.exists() and legacy_path.exists():
        path = legacy_path
        legacy = True
    if not path.exists():
        return []
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError) as exc:
        raise DownloadError(f"Could not read output manifest {path}: {exc}") from exc
    expected_version = LEGACY_MANIFEST_VERSION if legacy else MANIFEST_VERSION
    if (
        not isinstance(payload, dict)
        or payload.get("version") != expected_version
        or not isinstance(payload.get("files"), list)
        or (
            not legacy
            and payload.get("output_root") != str(output_dir.resolve())
        )
    ):
        raise DownloadError(f"Unsupported or malformed output manifest: {path}")
    entries = []
    seen_paths = set()
    for item in payload["files"]:
        if not isinstance(item, dict):
            raise DownloadError(f"Invalid output manifest entry in {path}")
        values = {
            key: item.get(key)
            for key in ("source", "path", "source_sha1", "content_sha1")
        }
        if any(not isinstance(value, str) for value in values.values()):
            raise DownloadError(f"Invalid output manifest strings in {path}")
        raw_path = values["path"]
        relative = PurePosixPath(raw_path)
        windows = PureWindowsPath(raw_path)
        path_key = _path_key(raw_path)
        try:
            _validate_filename(relative.name)
        except DownloadError as exc:
            raise DownloadError(
                f"Unsafe output manifest entry in {path}: {raw_path!r}"
            ) from exc
        if (
            relative.is_absolute()
            or windows.is_absolute()
            or bool(windows.drive)
            or "\\" in raw_path
            or "\x00" in raw_path
            or ".." in relative.parts
            or "." in relative.parts
            or len(relative.parts) < 2
            or raw_path != relative.as_posix()
            or path_key in seen_paths
            or not re.fullmatch(r"[0-9a-f]{40}", values["source_sha1"])
            or not re.fullmatch(r"[0-9a-f]{40}", values["content_sha1"])
        ):
            raise DownloadError(
                f"Unsafe output manifest entry in {path}: {raw_path!r}"
            )
        seen_paths.add(path_key)
        entries.append(values)
    return entries


def cleanup_stale_destinations(output_dir, layout, manifest_path=None):
    """Remove only unchanged files recorded by the previous atomic manifest."""
    output_dir = Path(output_dir)
    root = output_dir.resolve()
    previous = _read_manifest(output_dir, manifest_path)
    desired = {
        _path_key(destination.relative_path.as_posix())
        for destination in layout.destinations
    }
    desired_resolved = {
        _path_key((root / destination.relative_path).resolve().as_posix())
        for destination in layout.destinations
    }
    preserved = []
    removed = 0
    for entry in previous:
        relative_value = entry["path"]
        if _path_key(relative_value) in desired:
            continue
        path = root.joinpath(*PurePosixPath(relative_value).parts).resolve()
        try:
            path.relative_to(root)
        except ValueError as exc:
            raise DownloadError(
                f"Manifest path escapes the output root: {relative_value!r}"
            ) from exc
        if _path_key(path.as_posix()) in desired_resolved:
            continue
        if not path.exists():
            continue
        try:
            state = inspect_tags(path)
            unchanged = (
                state.managed
                and state.source_sha1 == entry["source_sha1"]
                and sha1_file(path) == entry["content_sha1"]
            )
        except (DownloadError, OSError):
            unchanged = False
        if not unchanged:
            preserved.append(relative_value)
            continue
        path.unlink()
        removed += 1
        try:
            path.parent.rmdir()
        except OSError:
            pass
    if preserved:
        raise DownloadError(
            "Preserved changed or unmanaged stale output(s): "
            + ", ".join(preserved)
        )
    return removed
