"""Cache freshness checks and atomic cache writes."""

import json
import tempfile
import time
from pathlib import Path

CACHE_TTL_SECONDS = 23 * 60 * 60 + 30 * 60
CACHE_TTL_DESCRIPTION = "23 hours 30 minutes"


def is_cache_fresh(path, now=None):
    """Return whether a cache file exists and is within the cache TTL."""
    path = Path(path)
    current_time = time.time() if now is None else now
    try:
        age = current_time - path.stat().st_mtime
    except OSError:
        return False
    return 0 <= age < CACHE_TTL_SECONDS


def read_text_if_fresh(path, now=None):
    """Read a fresh UTF-8 cache file, returning None when unavailable."""
    path = Path(path)
    if not is_cache_fresh(path, now):
        return None
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return None


def read_json_if_fresh(path, now=None):
    """Read fresh JSON, treating missing or malformed cache data as a miss."""
    text = read_text_if_fresh(path, now)
    if text is None:
        return None
    try:
        return json.loads(text)
    except ValueError:
        return None


def atomic_write_text(path, text):
    """Atomically replace a UTF-8 file, creating its parent directory."""
    path = Path(path)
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
            temporary_file.write(text)
        temporary_path.replace(path)
    finally:
        if temporary_path is not None:
            try:
                temporary_path.unlink()
            except OSError:
                pass


def atomic_write_json(path, payload):
    """Serialize and atomically replace a JSON cache file."""
    text = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    atomic_write_text(path, text)
