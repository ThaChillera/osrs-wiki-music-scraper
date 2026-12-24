"""OGG File-title parsing, imageinfo resolution, and metadata caching."""

import json
from dataclasses import asdict, dataclass
from pathlib import Path
from urllib.parse import unquote, urlsplit

from cache import read_json_if_fresh, atomic_write_json
from errors import DownloadError
from project_paths import get_metadata_cache_path, get_ogg_urls_path
from wiki_client import get_json

BATCH_SIZE = 50
MAX_REDIRECT_HOPS = 5
MAX_API_CONTINUATIONS = 20
METADATA_CACHE_VERSION = 2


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
            if not value or value.startswith("#"):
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
    pages = {}
    for page in query["pages"]:
        if isinstance(page, dict) and isinstance(page.get("title"), str):
            # The first imageinfo revision is current. Later continuation
            # pages can contain older revisions of the same File.
            pages.setdefault(page["title"], page)
    return pages


def _resolve_alias(title, aliases):
    seen = set()
    while title in aliases:
        if title in seen:
            raise DownloadError(f"redirect cycle detected at {title}")
        seen.add(title)
        title = aliases[title]
    return title


def _has_imageinfo(page):
    if page is None:
        return False
    imageinfo = page.get("imageinfo")
    return isinstance(imageinfo, list) and bool(imageinfo)


def _merge_pages(pages, query):
    """Merge new pages without replacing current imageinfo with older data."""
    for title, page in _pages_by_title(query).items():
        current = pages.get(title)
        if current is None or (_has_imageinfo(page) and not _has_imageinfo(current)):
            pages[title] = page


def _query_imageinfo(session, titles):
    """Query imageinfo and consume all API continuation responses."""
    params = {
        "action": "query",
        "titles": "|".join(titles),
        "prop": "imageinfo",
        "iiprop": "url|size|mime",
        "format": "json",
        "formatversion": "2",
        "redirects": "1",
    }
    combined = {"pages": [], "normalized": [], "redirects": []}
    seen_continuations = set()

    for _ in range(MAX_API_CONTINUATIONS + 1):
        payload = get_json(session, params)
        query = payload.get("query")
        if not isinstance(query, dict) or not isinstance(query.get("pages"), list):
            raise DownloadError("Wiki API response did not contain imageinfo pages.")

        combined["pages"].extend(query["pages"])
        for key in ("normalized", "redirects"):
            values = query.get(key, [])
            if isinstance(values, list):
                combined[key].extend(values)

        continuation = payload.get("continue")
        if continuation is None:
            return combined
        if not isinstance(continuation, dict):
            raise DownloadError("Wiki API returned invalid continuation data.")

        marker = json.dumps(continuation, sort_keys=True)
        if marker in seen_continuations:
            raise DownloadError("Wiki API repeated a continuation marker.")
        seen_continuations.add(marker)
        params.update(continuation)

    raise DownloadError("Wiki API exceeded the continuation limit.")


def resolve_audio_files(session, titles, batch_size=BATCH_SIZE):
    """Resolve titles in initial batches and global redirect follow-up waves."""
    if not 1 <= batch_size <= 50:
        raise ValueError("batch_size must be between 1 and 50")

    aliases = {}
    pages = {}
    resolved_pages = {}
    problems = []
    unresolved = list(titles)

    for offset in range(0, len(titles), batch_size):
        batch = titles[offset : offset + batch_size]
        query = _query_imageinfo(session, batch)
        aliases.update(_page_aliases(query))
        _merge_pages(pages, query)

    followup_hops = 0
    while unresolved:
        retry = []
        for source_title in unresolved:
            try:
                page_title = _resolve_alias(source_title, aliases)
            except DownloadError as exc:
                problems.append(f"{source_title} ({exc})")
                continue

            page = pages.get(page_title)
            if page is not None and "missing" in page:
                problems.append(f"{source_title} (missing File page)")
                continue
            if _has_imageinfo(page):
                resolved_pages[source_title] = page
                continue
            retry.append((source_title, page_title, page))

        if not retry:
            break
        if followup_hops >= MAX_REDIRECT_HOPS:
            for source_title, _, _ in retry:
                problems.append(
                    f"{source_title} (more than {MAX_REDIRECT_HOPS} redirect hops)"
                )
            break

        # Share each follow-up wave across all initial batches, with at most
        # 50 targets per HTTP request.
        query_titles = sorted({page_title for _, page_title, _ in retry})
        for offset in range(0, len(query_titles), BATCH_SIZE):
            query = _query_imageinfo(
                session, query_titles[offset : offset + BATCH_SIZE]
            )
            aliases.update(_page_aliases(query))
            _merge_pages(pages, query)
        followup_hops += 1

        still_unresolved = []
        for source_title, old_title, old_page in retry:
            try:
                new_title = _resolve_alias(source_title, aliases)
            except DownloadError as exc:
                problems.append(f"{source_title} ({exc})")
                continue

            new_page = pages.get(new_title)
            if new_title == old_title and new_page == old_page:
                if new_page is None or "missing" in new_page:
                    problems.append(f"{source_title} (missing File page)")
                else:
                    problems.append(f"{source_title} (no imageinfo)")
                continue
            still_unresolved.append(source_title)

        unresolved = still_unresolved

    records = []
    records_by_filename = {}
    for source_title in titles:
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
        if not isinstance(size, int) or isinstance(size, bool) or size < 0:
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
            current_identity = (
                existing.url,
                existing.page_title,
                existing.mime,
                existing.expected_size,
            )
            new_identity = (url, page["title"], mime, size)
            if current_identity != new_identity:
                raise DownloadError(
                    f"Multiple File pages map to the same filename: {filename}"
                )
        else:
            records_by_filename[filename] = record

        # Keep one record per source title so cache completeness can be
        # verified exactly. The transfer orchestrator deduplicates aliases.
        records.append(record)

    if problems:
        details = "; ".join(problems[:5])
        if len(problems) > 5:
            details += f"; and {len(problems) - 5} more"
        raise DownloadError(f"Could not resolve {len(problems)} File page(s): {details}")

    return records


def _audio_file_from_cache(item):
    if not isinstance(item, dict):
        raise ValueError("invalid cached audio record")

    values = {
        key: item.get(key)
        for key in ("source_title", "page_title", "url", "filename", "mime")
    }
    if any(not isinstance(value, str) for value in values.values()):
        raise ValueError("invalid cached audio strings")

    size = item.get("expected_size")
    if not isinstance(size, int) or isinstance(size, bool) or size < 0:
        raise ValueError("invalid cached audio size")
    if filename_from_url(values["url"]) != values["filename"]:
        raise ValueError("cached filename does not match its URL")

    return AudioFile(expected_size=size, **values)


def load_metadata_cache(titles, filename=None, now=None):
    """Load fresh metadata only when it matches the current scrape titles."""
    path = get_metadata_cache_path() if filename is None else Path(filename)
    payload = read_json_if_fresh(path, now)
    if not isinstance(payload, dict):
        return None
    if payload.get("version") != METADATA_CACHE_VERSION:
        return None
    if payload.get("source_titles") != list(titles):
        return None

    cached_files = payload.get("files")
    if not isinstance(cached_files, list) or not cached_files:
        return None
    try:
        records = [_audio_file_from_cache(item) for item in cached_files]
    except (TypeError, ValueError):
        return None

    # Successful resolution keeps one record per source title, in scrape
    # order. This rejects truncated or semantically incomplete cache files.
    if [record.source_title for record in records] != list(titles):
        return None

    records_by_filename = {}
    for record in records:
        identity = (
            record.url,
            record.page_title,
            record.mime,
            record.expected_size,
        )
        existing = records_by_filename.get(record.filename)
        if existing is not None and existing != identity:
            return None
        records_by_filename.setdefault(record.filename, identity)
    return records


def save_metadata_cache(records, titles, filename=None):
    """Atomically cache resolved records and their scrape-title fingerprint."""
    path = get_metadata_cache_path() if filename is None else Path(filename)
    payload = {
        "version": METADATA_CACHE_VERSION,
        "source_titles": list(titles),
        "files": [asdict(record) for record in records],
    }
    atomic_write_json(path, payload)
