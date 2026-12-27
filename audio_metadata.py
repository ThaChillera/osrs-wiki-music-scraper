"""OGG File-title parsing, imageinfo resolution, and metadata caching."""

import json
import re
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from urllib.parse import unquote, urlsplit
from uuid import UUID

from cache import read_json_if_fresh, atomic_write_json
from errors import DownloadError
from project_paths import get_metadata_cache_path, get_ogg_urls_path
from http_client import get_json

BATCH_SIZE = 50
MAX_REDIRECT_HOPS = 5
MAX_API_CONTINUATIONS = 20
METADATA_CACHE_VERSION = 6
SHA1_PATTERN = re.compile(r"^[0-9a-f]{40}$")


@dataclass(frozen=True)
class AudioFile:
    source_title: str
    page_title: str
    url: str
    filename: str
    mime: str
    expected_size: int
    title: str = ""
    artist: str = ""
    album: str = ""
    albums: tuple[str, ...] = ()
    musicbrainz_albumid: str = ""
    musicbrainz_albumids: tuple[str, ...] = ()
    # Position values align with explicit ``albums``; empty strings mean that
    # no confident unique MusicBrainz track match was available.
    track_numbers: tuple[str, ...] = ()
    disc_numbers: tuple[str, ...] = ()
    remote_sha1: str = ""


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


def fallback_title(file_title):
    """Return a cleaned File title for use only when track metadata is absent."""
    title = file_title.replace("_", " ")
    if title.lower().startswith("file:"):
        title = title[len("File:") :]
    if title.lower().endswith(".ogg"):
        title = title[: -len(".ogg")]
    return " ".join(title.split())


def _album_values(record):
    """Return structured album values, with a fallback for older callers."""
    if record.albums:
        return tuple(record.albums)
    return (record.album,) if record.album else ()


def _release_ids(record):
    """Return all assigned release IDs, with a singular-field fallback."""
    if record.musicbrainz_albumids:
        return tuple(record.musicbrainz_albumids)
    return (record.musicbrainz_albumid,) if record.musicbrainz_albumid else ()


def _valid_sha1(value):
    return isinstance(value, str) and SHA1_PATTERN.fullmatch(value) is not None


def _valid_musicbrainz_id(value):
    if not isinstance(value, str):
        return False
    if not value:
        return True
    try:
        parsed = UUID(value)
    except (ValueError, AttributeError):
        return False
    return str(parsed) == value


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
        "iiprop": "url|size|mime|sha1",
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

        remote_sha1 = info.get("sha1")
        if not _valid_sha1(remote_sha1):
            problems.append(f"{source_title} (missing or invalid SHA-1 metadata)")
            continue

        record = AudioFile(
            source_title=source_title,
            page_title=page["title"],
            url=url,
            filename=filename,
            mime=mime,
            expected_size=size,
            title=fallback_title(page["title"]),
            remote_sha1=remote_sha1,
        )
        existing = records_by_filename.get(filename)
        if existing is not None:
            current_identity = (
                existing.url,
                existing.page_title,
                existing.mime,
                existing.expected_size,
                existing.title,
                existing.artist,
                existing.album,
                existing.albums,
                existing.musicbrainz_albumid,
                existing.musicbrainz_albumids,
                existing.track_numbers,
                existing.disc_numbers,
                existing.remote_sha1,
            )
            new_identity = (
                url,
                page["title"],
                mime,
                size,
                record.title,
                record.artist,
                record.album,
                record.albums,
                record.musicbrainz_albumid,
                record.musicbrainz_albumids,
                record.track_numbers,
                record.disc_numbers,
                record.remote_sha1,
            )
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


def enrich_audio_files(
    session,
    records,
    include_musicbrainz=True,
    musicbrainz_resolver=None,
    track_lookup=None,
    overrides=None,
):
    """Add track-article tags and conservative MusicBrainz release IDs.

    The returned warnings describe metadata gaps; they do not fabricate values or
    prevent otherwise safe audio updates. Wiki lookup failures still raise.
    """
    from track_metadata import build_track_lookup, get_track_metadata

    manual_release_ids = {}
    if include_musicbrainz:
        from musicbrainz_overrides import load_overrides

        overrides = load_overrides() if overrides is None else overrides
    else:
        overrides = {}

    lookup = track_lookup or build_track_lookup(session)
    warnings = list(lookup.warnings)
    enriched = []
    for record in records:
        candidates = []
        issues = []
        # Imageinfo has already established that source_title and page_title
        # are aliases. Check each explicitly instead of treating their distinct
        # canonical File titles as evidence of two different tracks.
        for file_title in dict.fromkeys((record.page_title, record.source_title)):
            candidate, diagnostics = get_track_metadata(lookup, file_title)
            if candidate is not None:
                candidates.append(candidate)
            issues.extend(diagnostics)

        hard_issues = [
            issue
            for issue in issues
            if "ambiguous" in issue.casefold() or "invalid file" in issue.casefold()
        ]
        distinct_tracks = {
            (candidate.article_title, candidate.file_title): candidate
            for candidate in candidates
        }
        if hard_issues or len(distinct_tracks) > 1:
            track = None
            issues = hard_issues or [
                "Conflicting track articles were found for File aliases: "
                + ", ".join(
                    sorted(candidate.article_title for candidate in candidates)
                )
            ]
        elif distinct_tracks:
            track = next(iter(distinct_tracks.values()))
            issues = [
                issue
                for issue in issues
                if not issue.startswith("No track metadata is available")
            ]
        else:
            track = None

        for issue in issues:
            warnings.append(f"{record.filename}: {issue}")

        fallback = record.title or fallback_title(record.page_title)
        title = (track.title if track else "") or fallback
        artist = (track.artist if track else "").strip()
        album_source = track if track is not None else record
        albums = tuple(
            value.strip() for value in _album_values(album_source) if value.strip()
        )
        album = "; ".join(albums)
        override = overrides.get(record.filename)
        if override is not None:
            if len(override.albums) != len(albums) or set(override.albums) != set(albums):
                raise DownloadError(
                    f"Manual MusicBrainz override for {record.filename} does not "
                    f"match current albums: expected {override.albums}, found {albums}."
                )
            ids_by_album = dict(zip(override.albums, override.release_ids))
            manual_release_ids[record.filename] = tuple(
                ids_by_album[album] for album in albums
            )
        if track is None:
            warnings.append(
                f"{record.filename}: no unambiguous track article; using the "
                "cleaned File title and leaving ARTIST unset."
            )
        if not title:
            warnings.append(f"{record.filename}: TITLE is unavailable.")
        if not artist:
            warnings.append(f"{record.filename}: ARTIST is unavailable; leaving it unset.")
        if len(albums) > 1 and override is None:
            warnings.append(
                f"{record.filename}: multiple explicit albums ({album}); "
                "MUSICBRAINZ_ALBUMID left unset for manual resolution."
            )
        enriched.append(
            replace(
                record,
                title=title,
                artist=artist,
                album=album,
                albums=albums,
                musicbrainz_albumid="",
                musicbrainz_albumids=(),
                track_numbers=(),
                disc_numbers=(),
            )
        )

    if include_musicbrainz:
        from musicbrainz import MusicBrainzResolver, TrackIdentity

        unique_by_filename = {}
        for record in enriched:
            unique_by_filename.setdefault(record.filename, record)
        positions = {
            record.filename: [None] * len(_album_values(record))
            for record in unique_by_filename.values()
        }
        album_groups = {}
        manual_groups = {}
        for record in unique_by_filename.values():
            values = _album_values(record)
            if record.filename in manual_release_ids:
                for index, (album, release_id) in enumerate(
                    zip(values, manual_release_ids[record.filename])
                ):
                    key = (" ".join(album.split()).casefold(), release_id)
                    manual_groups.setdefault(key, []).append((record, index, album))
                continue
            if len(values) != 1:
                # Missing albums need no lookup; multi-album tracks require
                # manual assignment rather than guessing which release applies.
                continue
            key = " ".join(values[0].split()).casefold()
            album_groups.setdefault(key, []).append(record)

        owned_resolver = musicbrainz_resolver is None
        resolver = musicbrainz_resolver or MusicBrainzResolver()
        release_ids = {}
        try:
            # Reviewed release assignments remain authoritative. Detail lookups
            # add only confident one-to-one positions; failures leave numbers unset.
            for key in sorted(manual_groups):
                group = manual_groups[key]
                release_id = key[1]
                identities = [
                    TrackIdentity(
                        title=record.title,
                        artist=record.artist,
                        source_key=record.filename,
                    )
                    for record, _, _ in group
                ]
                match = resolver.lookup_release(release_id, identities)
                matched = (
                    match.status == "matched" and match.release_id == release_id
                )
                for record, index, album in group:
                    position = (
                        match.positions.get(record.filename) if matched else None
                    )
                    positions[record.filename][index] = position
                    if position is None:
                        detail = match.detail or "no unique one-to-one track match"
                        warnings.append(
                            f"{record.filename}: manual release for {album!r} retained; "
                            f"TRACKNUMBER left unset ({match.status}: {detail})"
                        )

            for key in sorted(album_groups):
                group = album_groups[key]
                album = group[0].album
                identities = [
                    TrackIdentity(
                        title=record.title,
                        artist=record.artist,
                        source_key=record.filename,
                    )
                    for record in group
                ]
                match = resolver.resolve(album, identities)
                if match.status == "matched" and _valid_musicbrainz_id(
                    match.release_id
                ) and match.release_id:
                    missing_positions = []
                    for record in group:
                        release_ids[record.filename] = (match.release_id,)
                        position = match.positions.get(record.filename)
                        positions[record.filename][0] = position
                        if position is None:
                            missing_positions.append(record.filename)
                    if missing_positions:
                        warnings.append(
                            f"Album {album!r}: TRACKNUMBER left unset for "
                            f"{', '.join(missing_positions)} "
                            f"({match.detail or 'no unique one-to-one track match'})"
                        )
                    continue

                detail = match.detail or "no confident unique release match"
                warnings.append(
                    f"Album {album!r}: MusicBrainz {match.status}; "
                    f"MUSICBRAINZ_ALBUMID and TRACKNUMBER left unset ({detail})"
                )
        finally:
            if owned_resolver:
                resolver.close()

        updated = []
        for record in enriched:
            release_ids_for_file = manual_release_ids.get(
                record.filename
            ) or release_ids.get(record.filename, ())
            positions_for_file = positions.get(
                record.filename, [None] * len(_album_values(record))
            )
            if len(positions_for_file) != len(_album_values(record)):
                raise DownloadError(
                    f"{record.filename}: MusicBrainz positions do not align with albums."
                )
            updated.append(
                replace(
                    record,
                    musicbrainz_albumid=(
                        release_ids_for_file[0] if release_ids_for_file else ""
                    ),
                    musicbrainz_albumids=release_ids_for_file,
                    track_numbers=tuple(
                        position.track_number if position is not None else ""
                        for position in positions_for_file
                    ),
                    disc_numbers=tuple(
                        (
                            str(position.disc_number)
                            if position is not None
                            and position.disc_number is not None
                            else ""
                        )
                        for position in positions_for_file
                    ),
                )
            )
        enriched = updated

    records_by_filename = {}
    for record in enriched:
        identity = replace(record, source_title="")
        previous = records_by_filename.setdefault(record.filename, identity)
        if previous != identity:
            raise DownloadError(
                f"Conflicting track metadata for aliases of {record.filename}"
            )

    # Avoid repeating the same gap for every alias of a File.
    return enriched, list(dict.fromkeys(warnings))


def _audio_file_from_cache(item):
    if not isinstance(item, dict):
        raise ValueError("invalid cached audio record")

    values = {
        key: item.get(key)
        for key in (
            "source_title",
            "page_title",
            "url",
            "filename",
            "mime",
            "title",
            "artist",
            "album",
            "musicbrainz_albumid",
            "remote_sha1",
        )
    }
    if any(not isinstance(value, str) for value in values.values()):
        raise ValueError("invalid cached audio strings")
    if not values["title"]:
        raise ValueError("invalid cached audio title")
    if not _valid_sha1(values["remote_sha1"]):
        raise ValueError("invalid cached audio SHA-1")
    if not _valid_musicbrainz_id(values["musicbrainz_albumid"]):
        raise ValueError("invalid cached MusicBrainz release ID")

    raw_albums = item.get("albums")
    if not isinstance(raw_albums, (list, tuple)) or any(
        not isinstance(value, str) or not value.strip() for value in raw_albums
    ):
        raise ValueError("invalid cached album list")
    albums = tuple(raw_albums)
    if len(set(albums)) != len(albums) or "; ".join(albums) != values["album"]:
        raise ValueError("cached album list does not match its display value")

    raw_release_ids = item.get("musicbrainz_albumids")
    if not isinstance(raw_release_ids, (list, tuple)) or any(
        not isinstance(value, str)
        or not value
        or not _valid_musicbrainz_id(value)
        for value in raw_release_ids
    ):
        raise ValueError("invalid cached MusicBrainz release ID list")
    release_ids = tuple(raw_release_ids)
    if len(release_ids) not in {0, len(albums)}:
        raise ValueError("cached MusicBrainz release IDs do not align with albums")
    if len(set(release_ids)) != len(release_ids):
        raise ValueError("duplicate cached MusicBrainz release IDs")
    if release_ids:
        if values["musicbrainz_albumid"] != release_ids[0]:
            raise ValueError("primary MusicBrainz release ID does not match the list")
    elif values["musicbrainz_albumid"]:
        raise ValueError("singular MusicBrainz release ID has no corresponding list")

    position_values = {}
    for key in ("track_numbers", "disc_numbers"):
        raw_values = item.get(key)
        if not isinstance(raw_values, (list, tuple)) or any(
            not isinstance(value, str) for value in raw_values
        ):
            raise ValueError(f"invalid cached {key}")
        if len(raw_values) not in {0, len(albums)}:
            raise ValueError(f"cached {key} do not align with albums")
        if key == "disc_numbers":
            invalid = any(
                value
                and (
                    re.fullmatch(r"[0-9]+", value) is None
                    or int(value) < 1
                )
                for value in raw_values
            )
        else:
            invalid = any(
                value
                and (
                    value != value.strip()
                    or any(ord(character) < 32 for character in value)
                )
                for value in raw_values
            )
        if invalid:
            raise ValueError(f"invalid cached {key} value")
        position_values[key] = tuple(raw_values)

    size = item.get("expected_size")
    if not isinstance(size, int) or isinstance(size, bool) or size < 0:
        raise ValueError("invalid cached audio size")
    if filename_from_url(values["url"]) != values["filename"]:
        raise ValueError("cached filename does not match its URL")

    return AudioFile(
        expected_size=size,
        albums=albums,
        musicbrainz_albumids=release_ids,
        **position_values,
        **values,
    )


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
            record.title,
            record.artist,
            record.album,
            record.albums,
            record.musicbrainz_albumid,
            record.musicbrainz_albumids,
            record.track_numbers,
            record.disc_numbers,
            record.remote_sha1,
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
