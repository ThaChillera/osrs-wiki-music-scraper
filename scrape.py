"""Retrieve OGG File-page links from the OSRS wiki Music page via its API."""

import sys
import tempfile
from pathlib import Path
from urllib.parse import quote

from project_paths import get_ogg_urls_path
from wiki_client import WikiClientError, create_session, get_json

FILE_NAMESPACE = 6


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
        raise WikiClientError(
            "Wiki API response did not contain parsed page links."
        ) from exc
    if not isinstance(links, list):
        raise WikiClientError("Wiki API returned an invalid parsed-link list.")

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


def save_urls_to_file(urls, filename=None):
    """Atomically replace the URL list after a successful scrape."""
    path = get_ogg_urls_path() if filename is None else Path(filename)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = None

    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=str(path.parent),
            prefix=path.name + ".",
            suffix=".tmp",
            delete=False,
        ) as temporary_file:
            temporary_path = Path(temporary_file.name)
            for url in urls:
                temporary_file.write(url + "\n")
        temporary_path.replace(path)
    finally:
        if temporary_path is not None and temporary_path.exists():
            temporary_path.unlink()


def main():
    with create_session() as session:
        urls = get_ogg_urls(session)

    if not urls:
        raise WikiClientError(
            "No OGG File links were found; refusing to replace ogg_urls.txt."
        )

    output_path = get_ogg_urls_path()
    save_urls_to_file(urls, output_path)
    print(f"Saved {len(urls)} OGG File links to {output_path}.")


if __name__ == "__main__":
    try:
        main()
    except (WikiClientError, OSError, ValueError) as exc:
        print(f"Scrape failed: {exc}", file=sys.stderr)
        sys.exit(1)
