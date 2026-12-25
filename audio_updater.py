"""Plan and apply safe local tagging and SHA-1-based audio updates."""

from dataclasses import dataclass
from pathlib import Path

from audio_downloader import download_to_temporary
from audio_tagger import (
    MANAGED_COMMENT,
    MANAGED_FORMAT_VERSION,
    MANAGED_VERSION_COMMENT,
    SOURCE_SHA1_COMMENT,
    STANDARD_COMMENT_KEYS,
    atomic_tag_file,
    build_comments,
    inspect_tags,
    sha1_file,
    tags_are_current,
    write_tags_verified,
)
from errors import DownloadError

MANAGED_KEYS = frozenset(
    {
        *STANDARD_COMMENT_KEYS,
        MANAGED_COMMENT,
        MANAGED_VERSION_COMMENT,
        SOURCE_SHA1_COMMENT,
    }
)


@dataclass(frozen=True)
class UpdatePlan:
    """A local decision; only download/update actions permit audio transfer."""

    action: str
    comments: dict


def _valid_sha1(value):
    return (
        isinstance(value, str)
        and len(value) == 40
        and all(character in "0123456789abcdef" for character in value)
    )


def _comments_for(audio):
    if not _valid_sha1(audio.remote_sha1):
        raise DownloadError(
            f"{audio.filename}: invalid remote SHA-1; refusing an unsafe update."
        )
    release_ids = getattr(audio, "musicbrainz_albumids", ()) or (
        (audio.musicbrainz_albumid,) if audio.musicbrainz_albumid else ()
    )
    return build_comments(
        title=audio.title,
        artist=audio.artist,
        album=audio.album,
        musicbrainz_albumid=release_ids,
        source_sha1=audio.remote_sha1,
    )


def plan_update(audio, destination):
    """Inspect one local file and return a non-network update decision."""
    destination = Path(destination)
    comments = _comments_for(audio)
    if not destination.exists():
        return UpdatePlan("download", comments)
    if not destination.is_file():
        raise DownloadError(f"Existing output path is not a file: {destination}")

    state = inspect_tags(destination)
    if state.managed:
        if (
            state.values.get(MANAGED_COMMENT) != (MANAGED_FORMAT_VERSION,)
            or state.format_version != MANAGED_FORMAT_VERSION
        ):
            raise DownloadError(
                f"{destination}: unsupported managed-file marker or format version "
                f"{state.format_version!r}; leaving it untouched."
            )
        if not _valid_sha1(state.source_sha1):
            raise DownloadError(
                f"{destination}: managed file has no valid source SHA-1; "
                "leaving it untouched."
            )
        if state.source_sha1 != audio.remote_sha1:
            return UpdatePlan("update", comments)
        if tags_are_current(destination, comments):
            return UpdatePlan("skip", comments)
        return UpdatePlan("tag", comments)

    # A File with any scraper-managed tag but no valid marker is not a legacy
    # untagged file. Do not claim or overwrite a potentially modified file.
    if any(state.values.get(key) for key in MANAGED_KEYS):
        raise DownloadError(
            f"{destination}: unmanaged or incomplete tag state; leaving it untouched."
        )

    try:
        local_sha1 = sha1_file(destination)
        actual_size = destination.stat().st_size
    except OSError as exc:
        raise DownloadError(
            f"Could not hash legacy file {destination} ({type(exc).__name__})."
        ) from exc
    if local_sha1 != audio.remote_sha1:
        raise DownloadError(
            f"Legacy file conflict for {destination}: local SHA-1 {local_sha1} "
            f"does not match remote SHA-1 {audio.remote_sha1}. It may be an "
            "older remote version or a locally modified file; leaving it untouched."
        )
    if actual_size != audio.expected_size:
        raise DownloadError(
            f"Legacy file {destination} matches the remote SHA-1 but its size "
            f"{actual_size} differs from metadata size {audio.expected_size}; "
            "leaving it untouched."
        )
    return UpdatePlan("tag", comments)


def _promote_temporary(temporary, destination):
    """Atomically promote a transferred and tagged temporary Ogg."""
    try:
        temporary.replace(destination)
    except OSError as exc:
        raise DownloadError(
            f"Could not atomically promote {temporary} to {destination} "
            f"({type(exc).__name__})."
        ) from exc


def update_audio_file(session, audio, output_dir, pacer=None):
    """Apply a plan and return downloaded, updated, tagged, or skipped."""
    output_dir = Path(output_dir)
    destination = output_dir / audio.filename
    plan = plan_update(audio, destination)

    if plan.action == "skip":
        return "skipped"
    if plan.action == "tag":
        atomic_tag_file(destination, plan.comments)
        return "tagged"
    if plan.action not in {"download", "update"}:
        raise DownloadError(f"Unknown update action {plan.action!r} for {destination}")

    # Keep transfer, tagging, and promotion as separate steps. The original
    # destination remains untouched until the temporary Ogg is fully verified.
    temporary = download_to_temporary(session, audio, output_dir, pacer=pacer)
    try:
        write_tags_verified(temporary, plan.comments)
        _promote_temporary(temporary, destination)
    finally:
        try:
            temporary.unlink()
        except OSError:
            pass

    return "downloaded" if plan.action == "download" else "updated"
