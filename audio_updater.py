"""Plan and apply safe local tagging, album copies, and SHA-1-based updates."""

import os
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath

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
SUPPORTED_MANAGED_FORMAT_VERSIONS = frozenset({"1", MANAGED_FORMAT_VERSION})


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


def _single_position(audio, attribute):
    values = getattr(audio, attribute, ()) or ()
    return values[0] if len(values) == 1 else ""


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
        track_number=_single_position(audio, "track_numbers"),
        disc_number=_single_position(audio, "disc_numbers"),
    )


def _validate_managed_state(state, destination):
    version = state.format_version
    if (
        state.values.get(MANAGED_COMMENT) != (version,)
        or version not in SUPPORTED_MANAGED_FORMAT_VERSIONS
    ):
        raise DownloadError(
            f"{destination}: unsupported managed-file marker or format version "
            f"{version!r}; leaving it untouched."
        )
    if not _valid_sha1(state.source_sha1):
        raise DownloadError(
            f"{destination}: managed file has no valid source SHA-1; "
            "leaving it untouched."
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
        _validate_managed_state(state, destination)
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

    _validate_legacy_source(audio, destination, state=state)
    return UpdatePlan("tag", comments)


def _validate_legacy_source(audio, destination, state=None):
    destination = Path(destination)
    state = inspect_tags(destination) if state is None else state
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


def _validate_local_source(audio, destination):
    """Accept a managed source hash or an exact, unmarked legacy source hash."""
    destination = Path(destination)
    if not destination.is_file():
        raise DownloadError(f"Local source is not a file: {destination}")
    state = inspect_tags(destination)
    if state.managed:
        _validate_managed_state(state, destination)
        if state.source_sha1 != audio.remote_sha1:
            raise DownloadError(
                f"Local source conflict for {destination}: managed source SHA-1 "
                f"{state.source_sha1} does not match {audio.remote_sha1}."
            )
        return
    _validate_legacy_source(audio, destination, state=state)


def _promote_temporary(temporary, destination):
    """Atomically promote a transferred and tagged temporary Ogg."""
    try:
        temporary.replace(destination)
    except OSError as exc:
        raise DownloadError(
            f"Could not atomically promote {temporary} to {destination} "
            f"({type(exc).__name__})."
        ) from exc


def _validate_audio_filename(audio):
    """Validate the basename also used for temporary downloads."""
    filename = audio.filename
    if not isinstance(filename, str):
        raise DownloadError(f"Unsafe audio filename: {filename!r}")
    relative = Path(filename)
    if (
        not filename
        or relative.is_absolute()
        or len(relative.parts) != 1
        or relative.name != filename
        or "\\" in filename
        or "\x00" in filename
        or any(ord(character) < 32 for character in filename)
        or filename.endswith((" ", "."))
        or PureWindowsPath(filename).drive
        or PurePosixPath(filename).suffix.lower() != ".ogg"
    ):
        raise DownloadError(f"Unsafe audio filename: {filename!r}")


def _output_destination(output_dir, destination, audio):
    """Return a confined destination, rejecting traversal and escaping symlinks."""
    _validate_audio_filename(audio)
    root = Path(output_dir).resolve()
    relative = Path(audio.filename if destination is None else destination)
    windows = PureWindowsPath(relative)
    if (
        relative.is_absolute()
        or not relative.parts
        or "." in relative.parts
        or ".." in relative.parts
        or "\\" in relative.as_posix()
        or "\x00" in relative.as_posix()
        or windows.drive
        or windows.is_absolute()
        or (destination is None and len(relative.parts) != 1)
    ):
        raise DownloadError(f"Unsafe output destination: {relative}")
    candidate = root / relative
    try:
        candidate.resolve().relative_to(root)
    except ValueError as exc:
        raise DownloadError(
            f"Output destination escapes the output root: {relative}"
        ) from exc
    return candidate


def update_audio_file(
    session, audio, output_dir, pacer=None, destination=None
):
    """Apply one plan and return downloaded, updated, tagged, or skipped."""
    output_dir = Path(output_dir)
    destination = _output_destination(output_dir, destination, audio)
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
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = download_to_temporary(session, audio, destination.parent, pacer=pacer)
    try:
        write_tags_verified(temporary, plan.comments)
        _promote_temporary(temporary, destination)
    finally:
        try:
            temporary.unlink()
        except OSError:
            pass

    return "downloaded" if plan.action == "download" else "updated"


def _cleanup_paths(paths):
    for path in paths:
        if path is None:
            continue
        try:
            Path(path).unlink()
        except OSError:
            pass


def _copy_to_temporary(source, destination, backup=False):
    """Copy bytes to a same-directory temporary file for atomic replacement."""
    source = Path(source)
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    descriptor, name = tempfile.mkstemp(
        prefix=f".{destination.name}.",
        suffix=".backup.ogg" if backup else ".tmp.ogg",
        dir=destination.parent,
    )
    temporary = Path(name)
    try:
        os.close(descriptor)
        shutil.copyfile(source, temporary)
        shutil.copymode(source, temporary)
        return temporary
    except Exception:
        try:
            os.close(descriptor)
        except OSError:
            pass
        _cleanup_paths((temporary,))
        raise


def _rollback_promoted(operations):
    errors = []
    for operation in reversed(operations):
        if not operation["promoted"]:
            continue
        destination = operation["destination"]
        backup = operation["backup"]
        try:
            if backup is None:
                destination.unlink()
            else:
                os.replace(backup, destination)
                operation["backup"] = None
            operation["promoted"] = False
        except OSError as exc:
            detail = f"{destination} ({type(exc).__name__})"
            if backup is not None:
                detail += f"; original backup preserved at {backup}"
            errors.append(detail)
    return errors


def update_album_files(
    session,
    source_audio,
    destinations,
    output_dir,
    pacer=None,
):
    """Update all album copies from one verified source, downloading at most once.

    ``destinations`` contains ``(album_specific_audio, relative_path)`` pairs.
    All local copies are staged and verified before any promotion. Existing
    destinations are backed up so promotion/verification failures can be rolled
    back. A validated flat source is removed only after every destination passes
    tag and source-SHA verification.
    """
    output_dir = Path(output_dir)
    destinations = tuple(destinations)
    if not destinations:
        raise ValueError("at least one album destination is required")

    operations = []
    seen_destinations = set()
    for audio, relative_path in destinations:
        destination = _output_destination(output_dir, relative_path, audio)
        destination_key = destination.as_posix().casefold()
        if destination_key in seen_destinations:
            raise DownloadError(f"Duplicate album destination: {destination}")
        seen_destinations.add(destination_key)
        plan = plan_update(audio, destination)
        operations.append(
            {
                "audio": audio,
                "destination": destination,
                "action": plan.action,
                "comments": plan.comments,
                "temporary": None,
                "backup": None,
                "promoted": False,
                "result": "skipped",
            }
        )

    flat_source = _output_destination(output_dir, None, source_audio)
    flat_exists = flat_source.exists()
    destination_paths = {item["destination"] for item in operations}
    if flat_exists and flat_source not in destination_paths:
        # An invalid flat file must never be bypassed by downloading a replacement.
        _validate_local_source(source_audio, flat_source)
        local_source = flat_source
    else:
        local_source = None
        for operation in operations:
            candidate = operation["destination"]
            if not candidate.exists():
                continue
            try:
                _validate_local_source(operation["audio"], candidate)
            except DownloadError:
                continue
            local_source = candidate
            break

    downloaded_index = None
    downloaded_temporary = None
    if local_source is None:
        downloaded_index = next(
            (
                index
                for index, operation in enumerate(operations)
                if operation["action"] in {"download", "update"}
            ),
            None,
        )
        if downloaded_index is None:
            raise DownloadError(
                f"{source_audio.filename}: no verified local source or download plan."
            )
        operation = operations[downloaded_index]
        destination = operation["destination"]
        destination.parent.mkdir(parents=True, exist_ok=True)
        downloaded_temporary = download_to_temporary(
            session,
            operation["audio"],
            destination.parent,
            pacer=pacer,
        )
        local_source = downloaded_temporary

    completed = False
    try:
        # Stage every copy/tag before changing any final destination.
        for index, operation in enumerate(operations):
            action = operation["action"]
            if action == "skip":
                continue
            destination = operation["destination"]
            if index == downloaded_index:
                temporary = downloaded_temporary
            else:
                temporary = _copy_to_temporary(local_source, destination)
            operation["temporary"] = temporary
            write_tags_verified(temporary, operation["comments"])

            if index == downloaded_index:
                operation["result"] = (
                    "downloaded" if action == "download" else "updated"
                )
            elif flat_exists:
                operation["result"] = "migrated"
            elif action == "tag":
                operation["result"] = "tagged"
            else:
                operation["result"] = "copied"

        # Back up every existing destination before the first promotion.
        for operation in operations:
            if operation["temporary"] is None:
                continue
            destination = operation["destination"]
            if destination.exists():
                operation["backup"] = _copy_to_temporary(
                    destination, destination, backup=True
                )

        try:
            for operation in operations:
                temporary = operation["temporary"]
                if temporary is None:
                    continue
                os.replace(temporary, operation["destination"])
                operation["temporary"] = None
                operation["promoted"] = True

            for operation in operations:
                destination = operation["destination"]
                if not tags_are_current(destination, operation["comments"]):
                    raise DownloadError(
                        f"Album destination verification failed: {destination}"
                    )
                state = inspect_tags(destination)
                if state.source_sha1 != operation["audio"].remote_sha1:
                    raise DownloadError(
                        f"Album source-SHA verification failed: {destination}"
                    )
        except Exception as exc:
            rollback_errors = _rollback_promoted(operations)
            if rollback_errors:
                raise DownloadError(
                    "Album update failed and rollback was incomplete: "
                    + ", ".join(rollback_errors)
                ) from exc
            raise

        if flat_exists and flat_source not in destination_paths:
            try:
                # Revalidate immediately before removal to avoid deleting a file
                # replaced concurrently after the copies were staged.
                _validate_local_source(source_audio, flat_source)
                flat_source.unlink()
            except Exception as exc:
                rollback_errors = _rollback_promoted(operations)
                if rollback_errors:
                    raise DownloadError(
                        "Flat-file removal failed and rollback was incomplete: "
                        + ", ".join(rollback_errors)
                    ) from exc
                raise
        completed = True
    finally:
        _cleanup_paths(
            [operation["temporary"] for operation in operations]
            + [downloaded_temporary]
        )
        # A failed restore must never clean up the only remaining original.
        _cleanup_paths(
            operation["backup"]
            for operation in operations
            if completed or not operation["promoted"]
        )

    return tuple(operation["result"] for operation in operations)
