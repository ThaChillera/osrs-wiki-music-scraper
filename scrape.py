"""Retrieve and cache OGG File-page links from the OSRS wiki Music page."""

import argparse
import sys
from pathlib import Path
from urllib.parse import quote

from audio_metadata import file_title_from_url
from cache import CACHE_TTL_DESCRIPTION, atomic_write_text, read_text_if_fresh
from project_paths import get_ogg_urls_path
from http_client import HttpClientError, create_session, get_json

FILE_NAMESPACE = 6
CACHE_HEADER_PREFIX = "# osrs-wiki-scraper_v1 count="


def get_ogg_urls(session, page="Music"):
    """Return canonical /w/File:...ogg links in their wiki page order."""
    payload = get_json(
        session,
        {
            "action": "parse",
            "page": page,
            "prop": "links",
            "format": "json",
            "formatversion": "2",
            "redirects": "1",
        },
    )

    try:
        links = payload["parse"]["links"]
    except (KeyError, TypeError) as exc:
        raise HttpClientError(
            "Wiki API response did not contain parsed page links."
        ) from exc
    if not isinstance(links, list):
        raise HttpClientError("Wiki API returned an invalid parsed-link list.")

    urls = []
    seen = set()
    for link in links:
        if not isinstance(link, dict) or link.get("ns") != FILE_NAMESPACE:
            continue

        # MediaWiki has used both '*' and 'title' for this value across
        # format versions, so accept either representation.
        title = link.get("title") or link.get("*")
        if not isinstance(title, str):
            continue
        title = title.replace("_", " ")
        if not title.startswith("File:"):
            title = f"File:{title}"
        if not title.endswith(".ogg") or title in seen:
            continue

        seen.add(title)
        urls.append("/w/" + quote(title.replace(" ", "_"), safe=":/"))

    return urls


def load_cached_urls(filename=None, now=None):
    """Load a URL list within the TTL only when its count and contents validate."""
    path = get_ogg_urls_path() if filename is None else Path(filename)
    text = read_text_if_fresh(path, now)
    if text is None:
        return None

    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines or not lines[0].startswith(CACHE_HEADER_PREFIX):
        return None
    try:
        expected_count = int(lines[0][len(CACHE_HEADER_PREFIX) :])
    except ValueError:
        return None

    urls = lines[1:]
    if not urls or len(urls) != expected_count:
        return None
    try:
        for url in urls:
            file_title_from_url(url)
    except ValueError:
        return None
    return urls


def save_urls_to_file(urls, filename=None):
    """Atomically replace the URL list after a successful scrape."""
    path = get_ogg_urls_path() if filename is None else Path(filename)
    header = f"{CACHE_HEADER_PREFIX}{len(urls)}\n"
    text = header + "".join(url + "\n" for url in urls)
    atomic_write_text(path, text)


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Scrape and cache OGG File links from the OSRS wiki Music page."
    )
    parser.add_argument(
        "--refresh",
        action="store_true",
        help="bypass and replace the cached scrape list",
    )
    args = parser.parse_args(argv)
    output_path = get_ogg_urls_path()

    if not args.refresh:
        urls = load_cached_urls(output_path)
        if urls is not None:
            print(
                f"Using {len(urls)} cached OGG File links from {output_path} "
                f"({CACHE_TTL_DESCRIPTION} TTL)."
            )
            return

    with create_session() as session:
        urls = get_ogg_urls(session)

    if not urls:
        raise HttpClientError(
            "No OGG File links were found; refusing to replace ogg_urls.txt."
        )

    save_urls_to_file(urls, output_path)
    print(f"Saved {len(urls)} OGG File links to {output_path}.")


if __name__ == "__main__":
    try:
        main()
    except (HttpClientError, OSError, ValueError) as exc:
        print(f"Scrape failed: {exc}", file=sys.stderr)
        sys.exit(1)
