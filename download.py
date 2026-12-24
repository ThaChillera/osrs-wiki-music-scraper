"""Resolve OGG File pages through the MediaWiki API and download the audio."""

import argparse
import sys
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote, urlsplit

import requests

from project_paths import get_ogg_urls_path
from wiki_client import WikiClientError, create_session, get_json

BATCH_SIZE = 50
MAX_REDIRECT_HOPS = 5
DOWNLOAD_TIMEOUT = (10, 120)


class DownloadError(RuntimeError):
    """Raised when audio metadata or files cannot be retrieved safely."""


@dataclass(frozen=True)
class AudioFile:
    source_title: str
    page_title: str
    url: str
    filename: str
    mime: str
    expected_size: int


def file_title_from_url(value):
    """Convert a relative or absolute wiki File URL to an API page title."""
    parsed = urlsplit(value)
    if parsed.netloc:
        if parsed.scheme != "https" or parsed.netloc != "oldschool.runescape.wiki":
            raise ValueError("only OSRS wiki File URLs are supported")

    path = unquote(parsed.path)
    if not path.startswith("/w/"):
        raise ValueError("expected a /w/File:... URL")

    title = path[len("/w/") :].replace("_", " ")
    if not title.startswith("File:") or not title.endswith(".ogg"):
        raise ValueError("expected a File:...ogg URL")
    return title


def read_file_titles(filename=None):
    """Read and deduplicate File titles while preserving their input order."""
    path = get_ogg_urls_path() if filename is None else Path(filename)
    titles = []
    seen = set()

    with path.open(encoding="utf-8") as input_file:
        for line_number, line in enumerate(input_file, start=1):
            value = line.strip()
            if not value:
                continue
            try:
                title = file_title_from_url(value)
            except ValueError as exc:
                raise DownloadError(
                    f"Invalid link on line {line_number} of {path}: {exc}"
                ) from exc
            if title not in seen:
                seen.add(title)
                titles.append(title)

    if not titles:
        raise DownloadError(f"No File links found in {path}; run scrape.py first.")
    return titles


def filename_from_url(url):
    """Decode a safe local OGG filename, excluding any URL query string."""
    parsed = urlsplit(url)
    if parsed.scheme != "https" or not parsed.netloc:
        raise ValueError("imageinfo returned a non-HTTPS audio URL")

    encoded_filename = parsed.path.rsplit("/", 1)[-1]
    filename = unquote(encoded_filename)
    if (
        not filename.lower().endswith(".ogg")
        or filename in {"", ".", ".."}
        or "/" in filename
        or "\\" in filename
        or "\x00" in filename
    ):
        raise ValueError("imageinfo returned an unsafe or non-OGG filename")
    return filename


def _page_aliases(query):
    aliases = {}
    for key in ("normalized", "redirects"):
        for item in query.get(key, []):
            if isinstance(item, dict) and "from" in item and "to" in item:
                aliases[item["from"]] = item["to"]
    return aliases


def _pages_by_title(query):
    return {
        page["title"]: page
        for page in query["pages"]
        if isinstance(page, dict) and isinstance(page.get("title"), str)
    }


def _resolve_alias(title, aliases):
    seen = set()
    while title in aliases:
        if title in seen:
            raise DownloadError(f"redirect cycle detected at {title}")
        seen.add(title)
        title = aliases[title]
    return title


def _query_imageinfo(session, titles):
    payload = get_json(
        session,
        {
            "action": "query",
            "titles": "|".join(titles),
            "prop": "imageinfo",
            "iiprop": "url|size|mime",
            "format": "json",
            "formatversion": "2",
            "redirects": "1",
        },
    )
    query = payload.get("query")
    if not isinstance(query, dict) or not isinstance(query.get("pages"), list):
        raise DownloadError("Wiki API response did not contain imageinfo pages.")
    return query


def _follow_file_redirects(session, source_title):
    """Follow unresolved redirect chains, with cycle and hop-limit detection."""
    aliases = {}
    pages = {}
    query_title = source_title

    for _ in range(MAX_REDIRECT_HOPS + 1):
        previous_aliases = aliases.copy()
        previous_pages = pages.copy()
        query = _query_imageinfo(session, [query_title])
        aliases.update(_page_aliases(query))
        pages.update(_pages_by_title(query))

        resolved_title = _resolve_alias(source_title, aliases)
        page = pages.get(resolved_title)
        if page is not None and "missing" in page:
            raise DownloadError("missing File page")

        imageinfo = page.get("imageinfo") if page is not None else None
        if isinstance(imageinfo, list) and imageinfo:
            return page

        if aliases == previous_aliases and pages == previous_pages:
            if page is None:
                raise DownloadError("missing File page")
            raise DownloadError("no imageinfo")
        query_title = resolved_title

    raise DownloadError(f"more than {MAX_REDIRECT_HOPS} redirect hops")


def resolve_audio_files(session, titles, batch_size=BATCH_SIZE):
    """Resolve File titles to direct audio URLs in batches of at most 50."""
    if not 1 <= batch_size <= 50:
        raise ValueError("batch_size must be between 1 and 50")

    records = []
    records_by_filename = {}
    problems = []

    for offset in range(0, len(titles), batch_size):
        batch = titles[offset : offset + batch_size]
        query = _query_imageinfo(session, batch)
        aliases = _page_aliases(query)
        pages = _pages_by_title(query)
        resolved_pages = {}

        for source_title in batch:
            try:
                page_title = _resolve_alias(source_title, aliases)
            except DownloadError as exc:
                problems.append(f"{source_title} ({exc})")
                continue

            page = pages.get(page_title)
            if page is not None and "missing" in page:
                problems.append(f"{source_title} (missing File page)")
                continue

            imageinfo = page.get("imageinfo") if page is not None else None
            if isinstance(imageinfo, list) and imageinfo:
                resolved_pages[source_title] = page
                continue

            # A redirect chain can require another query. Normal File pages
            # never take this slower path, so batches remain efficient.
            try:
                resolved_pages[source_title] = _follow_file_redirects(
                    session, source_title
                )
            except DownloadError as exc:
                problems.append(f"{source_title} ({exc})")

        # Rebuild records in input order, including pages resolved by a later
        # redirect query. Title matching is exact and case-sensitive.
        for source_title in batch:
            page = resolved_pages.get(source_title)
            if page is None:
                continue

            info = page["imageinfo"][0]
            url = info.get("url") if isinstance(info, dict) else None
            if not isinstance(url, str):
                problems.append(f"{source_title} (no direct audio URL)")
                continue

            try:
                filename = filename_from_url(url)
            except ValueError as exc:
                problems.append(f"{source_title} ({exc})")
                continue

            size = info.get("size")
            if (
                not isinstance(size, int)
                or isinstance(size, bool)
                or size < 0
            ):
                problems.append(f"{source_title} (missing or invalid size metadata)")
                continue

            mime = info.get("mime", "")
            if not isinstance(mime, str):
                problems.append(f"{source_title} (invalid MIME metadata)")
                continue

            record = AudioFile(
                source_title=source_title,
                page_title=page["title"],
                url=url,
                filename=filename,
                mime=mime,
                expected_size=size,
            )

            existing = records_by_filename.get(filename)
            if existing is not None:
                if existing.url == url and existing.page_title == record.page_title:
                    continue
                raise DownloadError(
                    f"Multiple File pages map to the same filename: {filename}"
                )

            records_by_filename[filename] = record
            records.append(record)

    if problems:
        details = "; ".join(problems[:5])
        if len(problems) > 5:
            details += f"; and {len(problems) - 5} more"
        raise DownloadError(f"Could not resolve {len(problems)} File page(s): {details}")

    return records


def _remove_temporary_file(path):
    try:
        path.unlink()
    except (FileNotFoundError, OSError):
        pass


def download_file(session, audio, output_dir):
    """Download one file atomically, returning 'downloaded' or 'skipped'."""
    output_dir = Path(output_dir)
    destination = output_dir / audio.filename

    if destination.exists():
        if not destination.is_file():
            raise DownloadError(f"Existing output path is not a file: {destination}")
        actual_size = destination.stat().st_size
        if actual_size != audio.expected_size:
            raise DownloadError(
                f"Existing file {destination} has size {actual_size}; expected "
                f"{audio.expected_size}. Refusing to overwrite it."
            )
        return "skipped"

    output_dir.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_name(destination.name + ".part")

    try:
        with session.get(
            audio.url, stream=True, timeout=DOWNLOAD_TIMEOUT
        ) as response:
            if response.status_code != 200:
                raise DownloadError(
                    f"Download failed for {audio.filename}: "
                    f"HTTP {response.status_code}"
                )
            with temporary.open("wb") as output_file:
                for chunk in response.iter_content(chunk_size=128 * 1024):
                    if chunk:
                        output_file.write(chunk)

        actual_size = temporary.stat().st_size
        if actual_size != audio.expected_size:
            raise DownloadError(
                f"Downloaded file {audio.filename} has size {actual_size}; "
                f"expected {audio.expected_size}."
            )
        temporary.replace(destination)
    except DownloadError:
        _remove_temporary_file(temporary)
        raise
    except (requests.RequestException, OSError) as exc:
        _remove_temporary_file(temporary)
        raise DownloadError(
            f"Download failed for {audio.filename} ({type(exc).__name__})."
        ) from exc

    return "downloaded"


def download_all(session, output_dir, input_path=None):
    """Resolve all metadata, then download every missing audio file."""
    titles = read_file_titles(input_path)
    audio_files = resolve_audio_files(session, titles)
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    print(f"Resolved {len(audio_files)} OGG audio files through the wiki API.")

    downloaded = 0
    skipped = 0
    failures = []
    total = len(audio_files)

    for index, audio in enumerate(audio_files, start=1):
        try:
            result = download_file(session, audio, output_dir)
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
    args = parser.parse_args(argv)

    with create_session() as session:
        download_all(session, args.output_dir)


if __name__ == "__main__":
    try:
        main()
    except (WikiClientError, DownloadError, OSError, ValueError) as exc:
        print(f"Download failed: {exc}", file=sys.stderr)
        sys.exit(1)
