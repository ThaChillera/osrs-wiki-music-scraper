"""Command-line orchestration for cached metadata and audio downloads."""

import argparse
import sys
from pathlib import Path

from audio_downloader import (
    DEFAULT_DOWNLOAD_DELAY,
    RequestPacer,
    download_file,
    non_negative_float,
)
from audio_metadata import (
    load_metadata_cache,
    read_file_titles,
    resolve_audio_files,
    save_metadata_cache,
)
from cache import CACHE_TTL_SECONDS
from errors import DownloadError
from wiki_client import WikiClientError, create_session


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


def download_all(
    session,
    output_dir,
    input_path=None,
    refresh=False,
    download_delay=DEFAULT_DOWNLOAD_DELAY,
    audio_session=None,
):
    """Load or resolve metadata, then download every missing audio file."""
    titles = read_file_titles(input_path)
    audio_files = None if refresh else load_metadata_cache(titles)
    from_cache = audio_files is not None

    if audio_files is None:
        audio_files = resolve_audio_files(session, titles)
        try:
            save_metadata_cache(audio_files, titles)
        except OSError as exc:
            print(f"Could not write the metadata cache: {exc}", file=sys.stderr)

    audio_files = _unique_audio_files(audio_files)
    if from_cache:
        print(
            f"Using {len(audio_files)} cached metadata records "
            f"({CACHE_TTL_SECONDS // 3600}-hour TTL)."
        )
    else:
        print(f"Resolved {len(audio_files)} OGG audio files through the wiki API.")

    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    pacer = RequestPacer(download_delay)
    transfer_session = session if audio_session is None else audio_session

    downloaded = 0
    skipped = 0
    failures = []
    total = len(audio_files)

    for index, audio in enumerate(audio_files, start=1):
        try:
            result = download_file(
                transfer_session, audio, output_dir, pacer=pacer
            )
        except DownloadError as exc:
            failures.append(str(exc))
            print(f"[{index}/{total}] {exc}", file=sys.stderr)
            continue

        if result == "downloaded":
            downloaded += 1
        else:
            skipped += 1
        print(f"[{index}/{total}] {result.capitalize()}: {audio.filename}")

    print(
        f"Finished: {downloaded} downloaded, {skipped} skipped, "
        f"{len(failures)} failed."
    )
    if failures:
        raise DownloadError(
            f"{len(failures)} download(s) failed; rerun download.py with "
            "the same output directory to retry."
        )

    return downloaded, skipped


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Download OGG files from the scraped OSRS wiki links."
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
        help="bypass and replace the cached imageinfo metadata",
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
    except (WikiClientError, DownloadError, OSError, ValueError) as exc:
        print(f"Download failed: {exc}", file=sys.stderr)
        sys.exit(1)
