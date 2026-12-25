"""Load and validate reviewed per-song MusicBrainz release assignments."""

import json
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

from errors import DownloadError

OVERRIDE_VERSION = 2
DEFAULT_OVERRIDE_PATH = Path(__file__).resolve().with_name(
    "musicbrainz_overrides.json"
)


@dataclass(frozen=True)
class SongOverride:
    albums: tuple[str, ...]
    release_ids: tuple[str, ...]


def _canonical_uuid(value):
    if not isinstance(value, str):
        return False
    try:
        return str(UUID(value)) == value
    except (ValueError, AttributeError):
        return False


def _validate_filename(filename):
    if (
        not isinstance(filename, str)
        or not filename.endswith(".ogg")
        or filename in {"", ".", ".."}
        or "/" in filename
        or "\\" in filename
        or "\x00" in filename
    ):
        raise DownloadError(f"Invalid filename in manual MusicBrainz overrides: {filename}")
    return filename


def load_overrides(path=None):
    """Expand compact album/release groups into per-song overrides.

    A song may occur in multiple groups. A missing file means no manual
    overrides; malformed data fails closed rather than being silently ignored.
    """
    path = DEFAULT_OVERRIDE_PATH if path is None else Path(path)
    if not path.exists():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError) as exc:
        raise DownloadError(f"Could not read manual MusicBrainz overrides: {exc}") from exc

    if (
        not isinstance(payload, dict)
        or payload.get("version") != OVERRIDE_VERSION
        or not isinstance(payload.get("assignments"), list)
    ):
        raise DownloadError("Invalid manual MusicBrainz override file structure.")

    memberships = {}
    seen_groups = set()
    for assignment in payload["assignments"]:
        if not isinstance(assignment, dict):
            raise DownloadError("Invalid manual MusicBrainz assignment group.")
        album = assignment.get("album")
        release_id = assignment.get("release_id")
        songs = assignment.get("songs")
        if not isinstance(album, str) or not album.strip():
            raise DownloadError("Invalid album in manual MusicBrainz overrides.")
        album = album.strip()
        if not _canonical_uuid(release_id):
            raise DownloadError(f"Invalid release UUID for album {album}.")
        if not isinstance(songs, (list, tuple)) or not songs:
            raise DownloadError(f"Invalid song list for manual override {album}.")

        group = (album, release_id)
        if group in seen_groups:
            raise DownloadError(f"Duplicate manual override group for {album}.")
        seen_groups.add(group)

        seen_songs = set()
        for filename in songs:
            _validate_filename(filename)
            if filename in seen_songs:
                raise DownloadError(
                    f"Duplicate song {filename} in manual override group {album}."
                )
            seen_songs.add(filename)
            memberships.setdefault(filename, []).append(group)

    overrides = {}
    for filename, groups in memberships.items():
        albums = tuple(album for album, _ in groups)
        release_ids = tuple(release_id for _, release_id in groups)
        if len(set(albums)) != len(albums):
            raise DownloadError(f"Duplicate album for manual override {filename}.")
        if len(set(release_ids)) != len(release_ids):
            raise DownloadError(f"Duplicate release ID for manual override {filename}.")
        overrides[filename] = SongOverride(
            albums=albums,
            release_ids=release_ids,
        )
    return overrides
