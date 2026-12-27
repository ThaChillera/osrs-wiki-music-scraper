"""Command-line orchestration for cached metadata and audio downloads."""

import argparse
import sys
from dataclasses import dataclass
from pathlib import Path

from audio_downloader import (
    DEFAULT_DOWNLOAD_DELAY,
    RequestPacer,
    non_negative_float,
)
from audio_updater import update_album_files
from audio_metadata import (
    enrich_audio_files,
    load_metadata_cache,
    read_file_titles,
    resolve_audio_files,
    save_metadata_cache,
)
from cache import CACHE_TTL_DESCRIPTION
from errors import DownloadError
from http_client import HttpClientError, create_session
from output_layout import (
    PLAYLIST_FILENAME,
    cleanup_stale_destinations,
    plan_output_layout,
    write_manifest,
    write_playlist,
)
from project_paths import get_output_manifest_path


@dataclass
class UpdateSummary:
    downloaded: int = 0
    updated: int = 0
    tagged: int = 0
    copied: int = 0
    migrated: int = 0
    skipped: int = 0
    failed: int = 0

    def record(self, result):
        attribute = {
            "downloaded": "downloaded",
            "updated": "updated",
            "tagged": "tagged",
            "copied": "copied",
            "migrated": "migrated",
            "skipped": "skipped",
        }.get(result)
        if attribute is None:
            raise ValueError(f"unknown audio update result: {result}")
        setattr(self, attribute, getattr(self, attribute) + 1)


def _unique_audio_files(audio_files):
    """Deduplicate aliases while retaining one record per title in the cache."""
    unique = []
    seen_filenames = set()
    for audio in audio_files:
        if audio.filename in seen_filenames:
            continue
        seen_filenames.add(audio.filename)
        unique.append(audio)
    return unique


def _print_metadata_gap_summary(audio_files):
    missing_title = sum(not audio.title for audio in audio_files)
    missing_artist = sum(not audio.artist for audio in audio_files)
    missing_album = sum(not audio.album for audio in audio_files)
    unresolved_release = sum(
        bool(audio.album) and not audio.musicbrainz_albumid for audio in audio_files
    )
    gaps = []
    if missing_title:
        gaps.append(f"{missing_title} without TITLE")
    if missing_artist:
        gaps.append(f"{missing_artist} without ARTIST")
    if missing_album:
        gaps.append(f"{missing_album} without an explicit ALBUM")
    if unresolved_release:
        gaps.append(
            f"{unresolved_release} with an album but no confident MUSICBRAINZ_ALBUMID"
        )
    release_identified = [
        audio for audio in audio_files if audio.albums and audio.musicbrainz_albumids
    ]
    unnumbered = sum(
        not any(audio.track_numbers) for audio in release_identified
    )
    if unnumbered:
        gaps.append(
            f"{unnumbered} release-identified source(s) without a unique TRACKNUMBER"
        )
    if gaps:
        print(
            "Metadata gaps (values left unset): " + "; ".join(gaps) + ".",
            file=sys.stderr,
        )

    explicit = [audio for audio in audio_files if audio.albums]
    release_coverage = sum(bool(audio.musicbrainz_albumids) for audio in explicit)
    assignment_count = sum(len(audio.albums) for audio in explicit)
    position_coverage = sum(
        bool(value) for audio in explicit for value in audio.track_numbers
    )
    print(
        f"MusicBrainz coverage: {release_coverage}/{len(explicit)} explicit-album "
        f"sources have confident release IDs; {position_coverage}/{assignment_count} "
        "album assignments have unique track positions. Unresolved tracks remain "
        "unnumbered and keep ALBUM unset in RuneScape: Uncategorized."
    )


def _print_metadata_warnings(warnings):
    """Report metadata gaps without flooding the terminal on large scrapes."""
    for warning in warnings[:25]:
        print(f"Metadata warning: {warning}", file=sys.stderr)
    if len(warnings) > 25:
        print(
            f"Metadata warning: and {len(warnings) - 25} more gap(s); "
            "unknown values were left unset.",
            file=sys.stderr,
        )


def download_all(
    session,
    output_dir,
    input_path=None,
    refresh=False,
    download_delay=DEFAULT_DOWNLOAD_DELAY,
    audio_session=None,
    musicbrainz_resolver=None,
):
    """Resolve metadata, then safely download, update, or locally tag files."""
    titles = read_file_titles(input_path)
    audio_files = None if refresh else load_metadata_cache(titles)
    from_cache = audio_files is not None
    metadata_warnings = []

    if audio_files is None:
        audio_files = resolve_audio_files(session, titles)
        audio_files, metadata_warnings = enrich_audio_files(
            session,
            audio_files,
            musicbrainz_resolver=musicbrainz_resolver,
        )
        try:
            save_metadata_cache(audio_files, titles)
        except OSError as exc:
            print(f"Could not write the metadata cache: {exc}", file=sys.stderr)

    audio_files = _unique_audio_files(audio_files)
    if from_cache:
        print(
            f"Using {len(audio_files)} cached metadata records "
            f"({CACHE_TTL_DESCRIPTION} TTL); remote updates are checked on refresh."
        )
    else:
        print(f"Resolved {len(audio_files)} OGG audio files through the wiki API.")
    _print_metadata_warnings(metadata_warnings)
    _print_metadata_gap_summary(audio_files)

    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    layout = plan_output_layout(audio_files)
    pacer = RequestPacer(download_delay)
    transfer_session = session if audio_session is None else audio_session

    summary = UpdateSummary()
    failures = []
    total = len(layout.destinations)
    completed = 0

    for source in layout.sources:
        destinations = tuple(
            (destination.audio, destination.relative_path)
            for destination in source.destinations
        )
        try:
            results = update_album_files(
                transfer_session,
                source.audio,
                destinations,
                output_dir,
                pacer=pacer,
            )
        except (DownloadError, OSError) as exc:
            summary.failed += len(destinations)
            failures.append(str(exc))
            print(f"{source.source_key}: {exc}", file=sys.stderr)
            completed += len(destinations)
            continue

        for destination, result in zip(source.destinations, results):
            completed += 1
            summary.record(result)
            print(
                f"[{completed}/{total}] {result.capitalize()}: "
                f"{destination.relative_path.as_posix()}"
            )

    print(
        f"Finished: {summary.downloaded} downloaded, {summary.updated} updated, "
        f"{summary.tagged} locally tagged, {summary.copied} locally copied, "
        f"{summary.migrated} migrated, {summary.skipped} skipped, "
        f"{summary.failed} failed."
    )
    if failures:
        raise DownloadError(
            f"{summary.failed} file update(s) failed; rerun download.py with "
            "the same output directory to retry local work or resolve conflicts."
        )

    removed = cleanup_stale_destinations(output_dir, layout)
    playlist_count = write_playlist(output_dir, layout)
    manifest_count = write_manifest(output_dir, layout)
    manifest_path = get_output_manifest_path(output_dir)
    print(
        f"Output layout: {len(layout.album_directories)} album directories, "
        f"{manifest_count} managed audio files, {playlist_count} playlist entries, "
        f"{removed} stale managed files removed. Wrote {PLAYLIST_FILENAME!r} and "
        f"cache manifest {str(manifest_path)!r}."
    )
    return summary


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Download and tag OGG files from the scraped OSRS wiki links."
    )
    parser.add_argument(
        "output_dir",
        metavar="OUTPUT_DIR",
        type=Path,
        help="directory in which downloaded OGG files are stored",
    )
    parser.add_argument(
        "--refresh",
        action="store_true",
        help="refresh wiki metadata and check remote SHA-1 updates",
    )
    parser.add_argument(
        "--download-delay",
        type=non_negative_float,
        default=DEFAULT_DOWNLOAD_DELAY,
        metavar="SECONDS",
        help=(
            "minimum delay between audio request starts "
            f"(default: {DEFAULT_DOWNLOAD_DELAY})"
        ),
    )
    args = parser.parse_args(argv)

    with create_session() as session:
        with create_session(retry_total=0) as audio_session:
            download_all(
                session,
                args.output_dir,
                refresh=args.refresh,
                download_delay=args.download_delay,
                audio_session=audio_session,
            )


if __name__ == "__main__":
    try:
        main()
    except (HttpClientError, DownloadError, OSError, ValueError) as exc:
        print(f"Download failed: {exc}", file=sys.stderr)
        sys.exit(1)
