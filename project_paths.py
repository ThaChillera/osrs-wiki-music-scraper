"""Filesystem locations used by the scraper and downloader."""

import hashlib
import os
from pathlib import Path

CACHE_APPLICATION_DIR = "osrs-wiki-scraper"
OGG_URLS_FILENAME = "ogg_urls.txt"
METADATA_FILENAME = "metadata.json"
MUSICBRAINZ_FILENAME = "musicbrainz.json"
OUTPUT_MANIFEST_DIR = "output-manifests"


def get_cache_dir():
    """Return the application directory under the XDG cache home."""
    configured_cache_home = os.environ.get("XDG_CACHE_HOME")
    cache_home = (
        Path(configured_cache_home).expanduser()
        if configured_cache_home
        else Path.home() / ".cache"
    )
    return cache_home / CACHE_APPLICATION_DIR


def get_ogg_urls_path():
    """Return the shared scrape-output path."""
    return get_cache_dir() / OGG_URLS_FILENAME


def get_metadata_cache_path():
    """Return the resolved imageinfo cache path."""
    return get_cache_dir() / METADATA_FILENAME


def get_musicbrainz_cache_path():
    """Return the persistent MusicBrainz lookup-cache path."""
    return get_cache_dir() / MUSICBRAINZ_FILENAME


def get_output_manifest_path(output_dir):
    """Return a distinct persistent manifest path for one resolved output root."""
    output_root = str(Path(output_dir).expanduser().resolve())
    digest = hashlib.sha256(output_root.encode("utf-8")).hexdigest()
    return get_cache_dir() / OUTPUT_MANIFEST_DIR / f"{digest}.json"
