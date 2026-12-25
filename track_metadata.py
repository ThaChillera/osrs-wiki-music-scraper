"""Extract track metadata from OSRS wiki music articles.

The lookup is keyed by canonical File titles.  It only queries article and
category data; audio resolution and external metadata services are deliberately
left to other modules.
"""

from dataclasses import dataclass, field
import html
import json
import re

from http_client import HttpClientError, get_json


@dataclass(frozen=True)
class TrackMetadata:
    article_title: str
    file_title: str
    title: str
    artist: str
    album: str
    albums: tuple[str, ...] = ()


@dataclass
class TrackLookup:
    entries: dict[str, TrackMetadata] = field(default_factory=dict)
    ambiguous: dict[str, tuple[str, ...]] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    article_count: int = 0


@dataclass
class _ParsedTemplate:
    name: str
    # A None key denotes a positional parameter.
    parameters: list[tuple[str | None, str]]
    end: int


_FILE_NAMESPACE_RE = re.compile(r"(?<![\w])file\s*:\s*", re.IGNORECASE)
_FILE_OGG_RE = re.compile(
    r"(?<![\w])file\s*:\s*[^\[\]<>|{}\n]+?\.ogg(?![\w.])",
    re.IGNORECASE,
)
_BREAK_RE = re.compile(r"<\s*/?\s*br\b[^>]*>", re.IGNORECASE)
_HTML_TAG_RE = re.compile(r"</?[A-Za-z][^>]*>")
_COMMENT_RE = re.compile(r"<!--.*?(?:-->|$)", re.DOTALL)

# Templates which only alter presentation.  Keeping their contents is more
# useful than exposing template markup as track metadata.
_WRAPPER_TEMPLATES = {
    "b",
    "big",
    "center",
    "em",
    "i",
    "lang",
    "nobold",
    "noitalic",
    "nowrap",
    "small",
    "smaller",
    "strong",
    "sub",
    "sup",
}
_LIST_TEMPLATES = {"flatlist", "hlist", "plainlist", "ubl", "unbulleted list"}
_SIMPLE_TEMPLATES = {
    "!": "|",
    "mdash": "—",
    "ndash": "–",
    "snd": " - ",
    "spaced ndash": " - ",
}


def _space_title(value):
    return re.sub(r"\s+", " ", value.replace("_", " ")).strip()


def _canonical_article_title(value):
    title = _space_title(value)
    if not title:
        return ""
    return title[:1].upper() + title[1:]


def canonical_file_title(value: str) -> str:
    """Return a normalized ``File:... .ogg`` title without lowering its name.

    MediaWiki treats underscores and whitespace alike, namespace names are
    case-insensitive, and the first title letter is capitalized.  Other letter
    case is significant and is therefore preserved.  The extension is
    normalized separately so OGG suffix case cannot create duplicate keys.
    """
    if not isinstance(value, str):
        raise ValueError("File title must be a string")

    title = _space_title(value)
    match = re.match(r"^file\s*:\s*(.*)$", title, re.IGNORECASE | re.DOTALL)
    if match is None:
        raise ValueError("expected a File namespace title")

    filename = match.group(1).strip()
    if len(filename) <= 4 or not filename.lower().endswith(".ogg"):
        raise ValueError("expected a File title ending in .ogg")
    if not filename[:-4].strip():
        raise ValueError("File title has an empty filename")

    filename = filename[:1].upper() + filename[1:-4] + ".ogg"
    return f"File:{filename}"


def _strip_comments(value):
    return _COMMENT_RE.sub("", value)


def _opening_at(text, index):
    """Return (opening token, closing token) for nested wiki markup."""
    if text.startswith("{{{", index):
        return "{{{", "}}}"
    if text.startswith("{{", index):
        return "{{", "}}"
    if text.startswith("[[", index):
        return "[[", "]]"
    return None


def _balanced_region(text, start):
    """Locate a balanced template/link and return its inner and outer spans."""
    opening = _opening_at(text, start)
    if opening is None:
        return None
    opener, closer = opening
    stack = [closer]
    index = start + len(opener)
    inner_start = index

    while index < len(text):
        nested = _opening_at(text, index)
        if nested is not None:
            stack.append(nested[1])
            index += len(nested[0])
            continue

        if text.startswith(stack[-1], index):
            closing = stack.pop()
            close_start = index
            index += len(closing)
            if not stack:
                return inner_start, close_start, index
            continue

        index += 1

    return None


def _split_top_level(text, delimiter, maxsplit=None):
    """Split on a one-character delimiter outside templates and links."""
    parts = []
    stack = []
    start = 0
    index = 0
    splits = 0

    while index < len(text):
        opening = _opening_at(text, index)
        if opening is not None:
            stack.append(opening[1])
            index += len(opening[0])
            continue

        if stack and text.startswith(stack[-1], index):
            closing = stack.pop()
            index += len(closing)
            continue

        if (
            not stack
            and text.startswith(delimiter, index)
            and (maxsplit is None or splits < maxsplit)
        ):
            parts.append(text[start:index])
            index += len(delimiter)
            start = index
            splits += 1
            continue

        index += 1

    parts.append(text[start:])
    return parts


def _parse_template_at(text, start):
    if text.startswith("{{{", start) or not text.startswith("{{", start):
        return None
    region = _balanced_region(text, start)
    if region is None:
        return None

    inner_start, close_start, end = region
    sections = _split_top_level(text[inner_start:close_start], "|")
    if not sections:
        return None

    parameters = []
    for section in sections[1:]:
        assignment = _split_top_level(section, "=", maxsplit=1)
        if len(assignment) == 2 and assignment[0].strip():
            parameters.append((assignment[0].strip(), assignment[1]))
        else:
            parameters.append((None, section))

    return _ParsedTemplate(sections[0].strip(), parameters, end)


def _normalized_template_name(name):
    return re.sub(r"[\s_]+", " ", name).strip().casefold()


def _find_infobox(wikitext):
    text = _strip_comments(wikitext)
    search_from = 0
    while True:
        start = text.find("{{", search_from)
        if start < 0:
            return None
        if text.startswith("{{{", start):
            search_from = start + 3
            continue

        parsed = _parse_template_at(text, start)
        if (
            parsed is not None
            and _normalized_template_name(parsed.name) == "infobox music"
        ):
            return parsed
        # Advance into the template as well: a real infobox may be nested in a
        # wrapper, and a similarly named decoy must not hide it.
        search_from = start + 2


def _parameter_values(template, name):
    return [
        value
        for key, value in template.parameters
        if key is not None and key.strip().casefold() == name
    ]


def _last_parameter(template, name):
    values = _parameter_values(template, name)
    return values[-1] if values else ""


def _clean_wikitext(value, line_break=" "):
    """Clean display text while retaining the information in wiki links."""
    text = _strip_comments(str(value))
    text = _replace_wiki_links(text, line_break)
    text = _replace_formatting_templates(text, line_break)
    text = _BREAK_RE.sub(line_break, text)
    text = _HTML_TAG_RE.sub("", text)
    text = re.sub(r"'{2,}", "", text)
    text = html.unescape(text)
    text = re.sub(r"(?m)^\s*[*#]+\s*", "", text)
    return re.sub(r"\s+", " ", text).strip()


def _replace_wiki_links(text, line_break):
    output = []
    index = 0
    while index < len(text):
        if not text.startswith("[[", index):
            output.append(text[index])
            index += 1
            continue

        region = _balanced_region(text, index)
        if region is None:
            output.append(text[index])
            index += 1
            continue

        inner_start, close_start, end = region
        sections = _split_top_level(text[inner_start:close_start], "|")
        # The first pipe separates the target from its display text.  Any
        # further top-level pipes belong to that display text.
        if len(sections) > 1:
            display = "|".join(sections[1:])
        else:
            # A target-only link displays the page title, for which MediaWiki
            # treats underscores as spaces.  Explicit display text is literal.
            display = _space_title(sections[0])
        output.append(_clean_wikitext(display, line_break))
        index = end

    return "".join(output)


def _replace_formatting_templates(text, line_break):
    output = []
    index = 0
    while index < len(text):
        if text.startswith("{{{", index):
            # Parameter markup is not track data.  Remove a balanced parameter
            # rather than mistaking it for a template with a similar name.
            region = _balanced_region(text, index)
            if region is not None:
                index = region[2]
                continue
        if not text.startswith("{{", index):
            output.append(text[index])
            index += 1
            continue

        parsed = _parse_template_at(text, index)
        if parsed is None:
            output.append(text[index])
            index += 1
            continue

        name = _normalized_template_name(parsed.name)
        values = [
            value
            for key, value in parsed.parameters
            if key is None or key.strip() == "1"
        ]
        if name in _SIMPLE_TEMPLATES:
            replacement = _SIMPLE_TEMPLATES[name]
        elif name in _LIST_TEMPLATES:
            replacement = line_break.join(values)
        elif name in _WRAPPER_TEMPLATES and values:
            replacement = values[-1]
        else:
            replacement = ""
        output.append(_clean_wikitext(replacement, line_break))
        index = parsed.end

    return "".join(output)


def _top_level_newlines_to_semicolons(value):
    """Treat physical lines as artist separators, but not lines inside markup."""
    text = _strip_comments(value)
    output = []
    stack = []
    index = 0
    while index < len(text):
        opening = _opening_at(text, index)
        if opening is not None:
            stack.append(opening[1])
            output.append(opening[0])
            index += len(opening[0])
            continue
        if stack and text.startswith(stack[-1], index):
            closing = stack.pop()
            output.append(closing)
            index += len(closing)
            continue
        if not stack and text[index] in "\r\n":
            if text.startswith("\r\n", index):
                index += 1
            output.append(";")
        else:
            output.append(text[index])
        index += 1
    return "".join(output)


def _clean_artist(value):
    prepared = _top_level_newlines_to_semicolons(value)
    cleaned = _clean_wikitext(prepared, line_break=";")
    # Some articles place the next composer directly after a role annotation
    # instead of using a delimiter. Preserve the role but separate the names.
    cleaned = re.sub(
        r"(\((?:original|arranger|composer)\))\s+(?=\S)",
        r"\1; ",
        cleaned,
        flags=re.IGNORECASE,
    )
    pieces = re.split(
        r"\s*(?:;+|,+|，|、|\s+and\s+|\s+&\s+)\s*",
        cleaned,
        flags=re.IGNORECASE,
    )
    artists = []
    seen = set()
    for piece in pieces:
        artist = piece.strip(" \t\r\n;,*#:")
        artist = re.sub(r"\s+", " ", artist).strip()
        if artist and artist.casefold() not in seen:
            artists.append(artist)
            seen.add(artist.casefold())
    return "; ".join(artists)


def _extract_file_targets(value):
    """Return canonical File targets and whether invalid references occurred."""
    text = _strip_comments(value)
    targets = []
    invalid = False
    plain_parts = []
    index = 0

    while index < len(text):
        if not text.startswith("[[", index):
            plain_parts.append(text[index])
            index += 1
            continue

        region = _balanced_region(text, index)
        if region is None:
            plain_parts.append(text[index])
            index += 1
            continue

        inner_start, close_start, end = region
        sections = _split_top_level(text[inner_start:close_start], "|")
        target = _clean_wikitext(sections[0]).lstrip(":").strip()
        if _FILE_NAMESPACE_RE.match(target):
            try:
                targets.append(canonical_file_title(target))
            except ValueError:
                invalid = True
        # Display text is not another File target, so exclude the whole link
        # from the plain-text pass below.
        plain_parts.append(" ")
        index = end

    plain = "".join(plain_parts)
    masked = list(plain)
    for match in _FILE_OGG_RE.finditer(plain):
        try:
            targets.append(canonical_file_title(match.group(0)))
        except ValueError:
            invalid = True
        for position in range(match.start(), match.end()):
            masked[position] = " "

    # A remaining File namespace denotes a malformed or non-Ogg reference.
    # Reject it rather than silently selecting a different valid target.
    if _FILE_NAMESPACE_RE.search("".join(masked)):
        invalid = True

    return targets, invalid


def _parse_album_values(value):
    """Return explicit album values without merging separate wiki links."""
    text = _strip_comments(str(value))
    links = []
    index = 0
    while index < len(text):
        if not text.startswith("[[", index):
            index += 1
            continue
        region = _balanced_region(text, index)
        if region is None:
            index += 1
            continue
        inner_start, close_start, end = region
        sections = _split_top_level(text[inner_start:close_start], "|")
        display = "|".join(sections[1:]) if len(sections) > 1 else sections[0]
        cleaned = _clean_wikitext(display)
        if cleaned:
            links.append(cleaned)
        index = end

    if len(links) > 1:
        return tuple(links)

    cleaned = _clean_wikitext(text)
    return (cleaned,) if cleaned else ()


def _parse_infobox(wikitext, article_title):
    template = _find_infobox(wikitext)
    if template is None:
        return None, "no balanced Infobox Music template"

    file_values = _parameter_values(template, "file")
    if not file_values or not any(value.strip() for value in file_values):
        return None, "Infobox Music has no explicit File:.ogg value"

    targets, invalid = _extract_file_targets("\n".join(file_values))
    unique_targets = sorted(set(targets))
    if invalid:
        return None, "Infobox Music contains an invalid or non-Ogg File reference"
    if not unique_targets:
        return None, "Infobox Music has no explicit File:.ogg value"
    if len(unique_targets) != 1:
        return None, "Infobox Music has conflicting File targets: " + ", ".join(
            unique_targets
        )

    albums = _parse_album_values(_last_parameter(template, "album"))
    metadata = TrackMetadata(
        article_title=article_title,
        file_title=unique_targets[0],
        title=_clean_wikitext(_last_parameter(template, "name")),
        artist=_clean_artist(_last_parameter(template, "composer")),
        album="; ".join(albums),
        albums=albums,
    )
    return metadata, ""


def parse_infobox_music(wikitext: str, article_title: str = "") -> TrackMetadata | None:
    """Parse the balanced Infobox Music template, if it has one unambiguous OGG."""
    if not isinstance(wikitext, str):
        return None
    metadata, _ = _parse_infobox(wikitext, article_title)
    return metadata


def _category_members(session, category):
    params = {
        "action": "query",
        "list": "categorymembers",
        "cmtitle": category,
        "cmnamespace": 0,
        "cmlimit": 500,
        "format": "json",
        "formatversion": "2",
    }
    members = []
    seen_continuations = set()

    while True:
        payload = get_json(session, params)
        query = payload.get("query")
        if not isinstance(query, dict) or not isinstance(
            query.get("categorymembers"), list
        ):
            raise HttpClientError(
                "Wiki API response did not contain category members."
            )
        for member in query["categorymembers"]:
            if isinstance(member, dict) and isinstance(member.get("title"), str):
                members.append(member["title"])

        continuation = payload.get("continue")
        if continuation is None:
            return members
        if not isinstance(continuation, dict):
            raise HttpClientError("Wiki API returned invalid continuation data.")
        marker = json.dumps(continuation, sort_keys=True)
        if marker in seen_continuations:
            raise HttpClientError("Wiki API repeated a category continuation marker.")
        seen_continuations.add(marker)
        # Replace rather than mutate so callers retaining earlier parameter
        # dictionaries (including mocks) see the request as actually sent.
        params = {**params, **continuation}


def _article_query(session, titles):
    payload = get_json(
        session,
        {
            "action": "query",
            "titles": "|".join(titles),
            "prop": "revisions",
            "rvprop": "content",
            "rvslots": "main",
            "format": "json",
            "formatversion": "2",
            "redirects": "1",
        },
    )
    query = payload.get("query")
    if not isinstance(query, dict) or not isinstance(query.get("pages"), list):
        raise HttpClientError("Wiki API response did not contain article pages.")
    return query


def _collect_aliases(queries):
    aliases = {}
    for query in queries:
        for key in ("normalized", "redirects"):
            values = query.get(key, [])
            if not isinstance(values, list):
                continue
            for item in values:
                if not isinstance(item, dict):
                    continue
                source = item.get("from")
                target = item.get("to")
                if isinstance(source, str) and isinstance(target, str):
                    source = _canonical_article_title(source)
                    target = _canonical_article_title(target)
                    if source and target:
                        aliases[source] = target
    return aliases


def _resolve_article_alias(title, aliases):
    current = _canonical_article_title(title)
    seen = set()
    while current in aliases:
        if current in seen:
            raise ValueError(f"article alias cycle detected at {current}")
        seen.add(current)
        current = _canonical_article_title(aliases[current])
    return current


def _collect_pages(queries, aliases):
    pages = {}
    priorities = {}
    for query in queries:
        for page in query["pages"]:
            if not isinstance(page, dict) or not isinstance(page.get("title"), str):
                continue
            page_title = _canonical_article_title(page["title"])
            try:
                title = _resolve_article_alias(page_title, aliases)
            except ValueError:
                title = page_title
            if not title:
                continue

            # A chained redirect can put an intermediate page and the final
            # page in different batches, both resolving to the same alias key.
            # Always prefer the page whose own title is that final target.
            priority = (
                page_title == title,
                "missing" not in page,
                _revision_content(page) is not None,
            )
            if title not in pages or priority > priorities[title]:
                pages[title] = page
                priorities[title] = priority
    return pages


def _revision_content(page):
    revisions = page.get("revisions")
    if not isinstance(revisions, list) or not revisions:
        return None
    revision = revisions[0]
    if not isinstance(revision, dict):
        return None
    slots = revision.get("slots")
    if not isinstance(slots, dict) or not isinstance(slots.get("main"), dict):
        return None
    content = slots["main"].get("content")
    if content is None:
        content = slots["main"].get("*")
    return content if isinstance(content, str) else None


def _record_metadata(lookup, metadata):
    file_title = metadata.file_title
    existing_articles = lookup.ambiguous.get(file_title)
    if existing_articles is not None:
        if metadata.article_title not in existing_articles:
            articles = tuple(
                sorted((*existing_articles, metadata.article_title))
            )
            lookup.ambiguous[file_title] = articles
            lookup.warnings.append(
                f"{file_title} has an additional claimant; all articles: "
                + ", ".join(articles)
                + "."
            )
        return

    existing = lookup.entries.get(file_title)
    if existing is None:
        lookup.entries[file_title] = metadata
        return
    if existing.article_title == metadata.article_title:
        return

    articles = tuple(sorted((existing.article_title, metadata.article_title)))
    lookup.ambiguous[file_title] = articles
    del lookup.entries[file_title]
    lookup.warnings.append(
        f"{file_title} is claimed by multiple articles: {', '.join(articles)}."
    )


def build_track_lookup(
    session,
    categories=("Category:Music tracks", "Category:Unlisted music tracks"),
    batch_size=50,
) -> TrackLookup:
    """Build a File-title lookup from category articles and their wikitext.

    ``article_count`` counts distinct canonical article titles encountered,
    including missing pages, after normalized/redirect aliases are deduplicated.
    """
    if (
        not isinstance(batch_size, int)
        or isinstance(batch_size, bool)
        or not 1 <= batch_size <= 50
    ):
        raise ValueError("batch_size must be between 1 and 50")

    lookup = TrackLookup()
    article_titles = []
    seen_titles = set()
    seen_categories = set()
    for category in categories:
        if category in seen_categories:
            continue
        seen_categories.add(category)
        for title in _category_members(session, category):
            canonical = _canonical_article_title(title)
            if canonical and canonical not in seen_titles:
                seen_titles.add(canonical)
                article_titles.append(canonical)

    queries = []
    for offset in range(0, len(article_titles), batch_size):
        queries.append(
            _article_query(session, article_titles[offset : offset + batch_size])
        )

    aliases = _collect_aliases(queries)
    pages = _collect_pages(queries, aliases)
    processed = set()

    for requested_title in article_titles:
        try:
            resolved_title = _resolve_article_alias(requested_title, aliases)
        except ValueError as exc:
            lookup.warnings.append(f"{requested_title}: {exc}.")
            continue

        page = pages.get(resolved_title)
        article_title = (
            _canonical_article_title(page["title"])
            if page is not None
            else resolved_title
        )
        # Use the final alias target as the deduplication identity.  This also
        # handles a redirect page returned under its source title.
        if page is not None:
            try:
                article_title = _resolve_article_alias(article_title, aliases)
            except ValueError:
                pass
        if not article_title or article_title in processed:
            continue
        processed.add(article_title)
        lookup.article_count += 1

        if page is None:
            lookup.warnings.append(f"{article_title}: article page was not returned.")
            continue
        if "missing" in page:
            lookup.warnings.append(f"{article_title}: article page is missing.")
            continue

        wikitext = _revision_content(page)
        if wikitext is None:
            lookup.warnings.append(
                f"{article_title}: article has no main-slot wikitext content."
            )
            continue

        metadata, problem = _parse_infobox(wikitext, article_title)
        if metadata is None:
            lookup.warnings.append(f"{article_title}: {problem}.")
            continue

        missing = [
            label
            for label, value in (
                ("title", metadata.title),
                ("artist", metadata.artist),
            )
            if not value
        ]
        if missing:
            lookup.warnings.append(
                f"{article_title}: missing {', '.join(missing)} metadata."
            )
        _record_metadata(lookup, metadata)

    return lookup


def get_track_metadata(
    lookup: TrackLookup, *file_titles: str
) -> tuple[TrackMetadata | None, list[str]]:
    """Resolve all supplied File aliases, rejecting gaps and conflicts."""
    if not file_titles:
        return None, ["No File titles were supplied."]

    diagnostics = []
    canonical_titles = []
    seen = set()
    for supplied in file_titles:
        try:
            canonical = canonical_file_title(supplied)
        except ValueError as exc:
            diagnostics.append(f"Invalid File title {supplied!r}: {exc}.")
            continue
        if canonical not in seen:
            seen.add(canonical)
            canonical_titles.append(canonical)

    matches = []
    for title in canonical_titles:
        ambiguous_articles = lookup.ambiguous.get(title)
        if ambiguous_articles:
            diagnostics.append(
                f"{title} is ambiguous between articles: "
                + ", ".join(ambiguous_articles)
                + "."
            )
        metadata = lookup.entries.get(title)
        if metadata is not None:
            if ambiguous_articles:
                diagnostics.append(
                    f"{title} has both an entry and an ambiguous mapping."
                )
            else:
                matches.append((title, metadata))
        elif not ambiguous_articles:
            diagnostics.append(f"No track metadata is available for {title}.")

    if len(canonical_titles) > 1:
        diagnostics.append(
            "Supplied aliases resolve to distinct File titles: "
            + ", ".join(canonical_titles)
            + "."
        )

    if diagnostics or len(matches) != 1 or len(canonical_titles) != 1:
        if not diagnostics:
            diagnostics.append("The supplied File aliases do not identify one track.")
        return None, diagnostics
    return matches[0][1], []
