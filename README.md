# OSRS Wiki Music Scraper

This project downloads the OGG music files linked from the [OSRS wiki Music page](https://oldschool.runescape.wiki/w/Music) into a command-line destination directory.

## Run the complete pipeline

From the project directory:

```sh
./run.sh output
```

`output` is the required `OUTPUT_DIR` argument. Replace it with the desired audio destination. Relative destinations resolve from the project directory.

Optional settings follow the destination:

```sh
./run.sh output --refresh
./run.sh output --download-delay 0.5
```

- `--download-delay SECONDS` sets the minimum interval between audio request starts, including retries and redirects. The default is **0.25 seconds**; downloads remain sequential. Set it to `0` for no added delay.
- `--refresh` bypasses and replaces the scrape and resolved-metadata caches, then checks each local file's source SHA-1. Files whose remote audio hash is unchanged are not downloaded again.

`run.sh` sources `proxy.sh`, verifies the proxy with direct and proxied public-IP checks, prepares `.venv`, installs `requirements.txt`, and runs `main.py`. Every runtime outbound request—including OSRS wiki, audio, and MusicBrainz requests—must use this proxy; only the public-IP baseline check is intentionally direct. The script uses an existing valid `.venv/bin/python` first, so virtualenv activation and a system Python on `PATH` are unnecessary. Only virtualenv creation searches for `python3` or `python`. Python 3.10 or newer and `curl` are required. Omitting `OUTPUT_DIR` produces a usage error before proxy or network steps.

## Metadata and Ogg Vorbis tags

Track articles are discovered through the wiki's music-track categories. Their explicit `Infobox Music` `file` fields are mapped back to the scraped File titles; ambiguous mappings are rejected rather than guessed. The following Vorbis comments are managed:

| Comment | Source and behavior |
| --- | --- |
| `TITLE` | The track article's `name`. A cleaned File title is used only when no track name is available. |
| `ARTIST` | The article's `composer` value(s), with multiple composers separated by semicolons. Unknown composers are left unset and reported. |
| `ALBUM` | Only explicit article `album` values. Each album copy carries one exact album value. Tracks without an explicit album remain unset and are reported as unresolved. |
| `MUSICBRAINZ_ALBUMID` | A MusicBrainz **release** UUID from a confident automated match or a reviewed manual override. Each album copy carries only its matching release ID. Unresolved assignments remain unset and are reported. |
| `TRACKNUMBER` | The MusicBrainz `track.number`, falling back to `track.position`, only for a unique one-to-one title/alias match. Artist evidence is used for automated release discovery, never to select a track number. Ambiguous or unavailable positions remain unset; wiki infobox numbers are never used. |
| `DISCNUMBER` | The MusicBrainz medium position for an unambiguous multi-medium release. It remains unset when medium positions cannot distinguish discs safely. |

`ALBUMARTIST` is deliberately neither added nor managed. MusicBrainz lookups are resolved once per distinct single-album/track set, use the same required SOCKS proxy as wiki requests, and are paced to respect the rate limit. Album searches and comparisons normalize punctuation and known `(OSRS)` / `(Original Soundtrack)` suffixes, with a raw-title fallback when a normalized search is empty. Reviewed track-title and artist-name aliases handle documented variants; explicit original composers—or the primary composer when no role is stated—are required, while additional arrangers are optional. Positions retain source filename, medium/track positions, and track/recording IDs internally, and are emitted only for unique one-to-one matches. Reviewed assignments in `musicbrainz_overrides.json` take precedence over automated matching and receive their own paced, cached release-detail lookups. Version 2 stores compact `{album, release_id, songs}` groups; a song may appear in multiple groups, and the loader validates the data and orders each song’s IDs by its current wiki album list. A reviewed ID is retained if its detail lookup fails, but its track number remains unset and the gap is reported. Transient failures receive up to **60 attempts per request**, honoring `Retry-After`. Matched, missing, and ambiguous outcomes and positions are cached persistently using matcher cache version 6. The default User-Agent includes the app version and [project repository](https://github.com/ThaChillera/osrs-wiki-music-scraper) as its contact URL; set `MUSICBRAINZ_USER_AGENT` to override it. Cover-art downloading and embedding are **not** implemented.

Every managed file also contains `OSRS_WIKI_MANAGED=2`, `OSRS_WIKI_MANAGED_VERSION=2`, and `OSRS_WIKI_SOURCE_SHA1=<original remote audio SHA-1>`. Version 1 files are accepted for local migration. The source comment records the untagged remote version; it is not the hash of the tagged local file.

## Daily systemd timer

The timer runs daily with `Persistent=true` and a randomized delay of up to 30 minutes. The instance templates use `/opt/osrs-wiki-music-scraper` as the project directory and accept the audio destination as the instance argument. They source the project's `proxy.sh`, allow long downloads with `TimeoutStartSec=0`, and use the default cache for the account running the service.

The service passes `%f`, which reconstructs the absolute storage path from the instance argument, to `run.sh`. The timer uses `%i` to start the service instance with the same escaped argument. The examples below use `$HOME/music` as the storage path; replace it inline as needed and create the directory:

```sh
mkdir -p "$HOME/music"
```

### Link the instance templates

For a user manager:

```sh
mkdir -p "$HOME/.config/systemd/user"
ln -s /opt/osrs-wiki-music-scraper/systemd/osrs-wiki-scraper@.service "$HOME/.config/systemd/user/osrs-wiki-scraper@.service"
ln -s /opt/osrs-wiki-music-scraper/systemd/osrs-wiki-scraper@.timer "$HOME/.config/systemd/user/osrs-wiki-scraper@.timer"
```

For the system manager:

```sh
sudo mkdir -p /etc/systemd/system
sudo ln -s /opt/osrs-wiki-music-scraper/systemd/osrs-wiki-scraper@.service /etc/systemd/system/osrs-wiki-scraper@.service
sudo ln -s /opt/osrs-wiki-music-scraper/systemd/osrs-wiki-scraper@.timer /etc/systemd/system/osrs-wiki-scraper@.timer
```

### Activate with a storage path

For a user manager:

```sh
systemctl --user daemon-reload
systemctl --user enable --now "$(systemd-escape --path --template=osrs-wiki-scraper@.timer "$HOME/music")"
```

For the system manager:

```sh
sudo systemctl daemon-reload
sudo systemctl enable --now "$(systemd-escape --path --template=osrs-wiki-scraper@.timer "$HOME/music")"
```

Each storage path has its own service and timer instance. A user service runs as your account; a system service runs as root, so its default cache is the root account's home cache. Keep the project and proxy file readable by the service account, and keep root-executed project files writable only by trusted administrators. Disable the previous timer before activating a different storage path, and avoid concurrent instances because they share the cache.

### Manual starts, logs, and stopping

```sh
systemctl --user start "$(systemd-escape --path --template=osrs-wiki-scraper@.service "$HOME/music")"
sudo systemctl start "$(systemd-escape --path --template=osrs-wiki-scraper@.service "$HOME/music")"
systemctl --user list-timers 'osrs-wiki-scraper@*.timer'
sudo systemctl list-timers 'osrs-wiki-scraper@*.timer'
journalctl --user -u "$(systemd-escape --path --template=osrs-wiki-scraper@.service "$HOME/music")"
sudo journalctl -u "$(systemd-escape --path --template=osrs-wiki-scraper@.service "$HOME/music")"
```

Stop the active timer with `systemctl --user disable --now "$(systemd-escape --path --template=osrs-wiki-scraper@.timer "$HOME/music")"` or `sudo systemctl disable --now "$(systemd-escape --path --template=osrs-wiki-scraper@.timer "$HOME/music")"`. Rerun the appropriate `daemon-reload` command after editing a unit file.

### Python preflight failures

`run.sh` uses an existing valid `.venv/bin/python` before searching `PATH`. If the service reports that Python 3.10 or newer is required, run the script once as the service account to create or repair the virtualenv, then restart the service instance:

```sh
/opt/osrs-wiki-music-scraper/run.sh /opt/osrs-wiki-music-scraper/output
```

Only virtualenv creation depends on finding `python3` or `python` on the service's `PATH`.

## Cache TTL and locations

The scraper and downloader share `project_paths.py` to locate these files:

- Scrape list: `$XDG_CACHE_HOME/osrs-wiki-scraper/ogg_urls.txt`.
- Resolved metadata: `$XDG_CACHE_HOME/osrs-wiki-scraper/metadata.json` (schema version 6).
- MusicBrainz outcomes and positions: `$XDG_CACHE_HOME/osrs-wiki-scraper/musicbrainz.json` (schema version 6; persistent, no TTL).
- Per-output manifests: `$XDG_CACHE_HOME/osrs-wiki-scraper/output-manifests/<SHA-256-of-resolved-output-path>.json` (schema version 2; persistent, no TTL). Each manifest records its output root to prevent cross-library use.

When `XDG_CACHE_HOME` is unset or empty, the base directory is `~/.cache`.

The scrape and resolved-metadata caches have a **23 hours 30 minutes TTL** (84,600 seconds) based on their file modification times:

- A fresh cache supplies the scrape list and metadata without wiki API requests. A fresh metadata cache does **not** check for remote updates; TTL expiry or `--refresh` performs that check.
- Metadata is accepted only when its schema version, saved title list, complete ordered records, new tag fields, and remote SHA-1 values validate. Older cache versions automatically miss and refresh. Alias records are deduplicated for transfer.
- The scrape file starts with a versioned URL-count header. Missing headers, count mismatches, truncation, and invalid URLs cause a cache refresh.
- After 23 hours 30 minutes, the next pipeline run refreshes the caches automatically. This matches the shortest interval between daily timer runs with the randomized delay.
- `--refresh` refreshes both TTL caches immediately. Newly added or changed wiki tracks and remote audio can wait until the TTL expires or `--refresh` is used. Unchanged SHA-1 values do not cause downloads, even if a URL changes.
- The shared resolved-metadata cache cannot identify the version in a particular output directory. Each managed Ogg therefore carries its own `OSRS_WIKI_SOURCE_SHA1` comment for per-file update decisions.

With the current 868 titles, an uncached run uses one scrape request, batched File imageinfo requests, category/track-article batches, and variable per-album MusicBrainz lookups. Missing or changed audio adds one verified transfer per file. A repeat within the TTL with every file correctly tagged uses no wiki, MusicBrainz, or audio requests.

Audio files are written below the required `OUTPUT_DIR` argument in one sanitized directory per effective album. Explicit album spelling is preserved in tags. Tracks without an explicit album go in `RuneScape- Uncategorized` while their `ALBUM` tag remains unset. The output root also contains `All OSRS Music.m3u8`. The atomic output manifest is stored separately in the cache, not in the audio library.

## Project modules

- `scrape.py` retrieves and caches the Music page's OGG File links.
- `audio_metadata.py` parses File titles, resolves imageinfo with SHA-1 in batches of 50, consumes continuations and redirects, enriches track tags, and reads/writes complete versioned metadata cache data.
- `track_metadata.py` discovers category articles, batch-fetches wikitext, parses balanced `Infobox Music` templates, cleans wiki markup, and rejects ambiguous File mappings.
- `musicbrainz.py` performs conservative, paced release matching and persistently caches matched, missing, and ambiguous outcomes.
- `musicbrainz_overrides.py` expands and validates compact album/release groups before automated matching.
- `audio_downloader.py` paces every audio attempt, including bounded retries and HTTPS redirects, verifies original-byte size and SHA-1, and returns a raw `NAME.ogg.part` path. It does not tag or promote files. The CLI gives audio a session with transport retries disabled so these attempts remain paced.
- `audio_tagger.py` reads, compares, writes, and verifies managed Vorbis comments. Local tagging of an existing file uses a same-directory temporary copy and atomic replacement.
- `audio_updater.py` makes local download/update/tag/skip decisions and coordinates distinct transfer, tagging, cleanup, final-promotion, album-copy, flat-migration, and rollback steps.
- `output_layout.py` plans safe album destinations, alphabetical playlists, and content-hashed manifest cleanup.
- `download.py` provides the downloader CLI and coordinates cache use, metadata resolution, album updates, reporting, transfers, playlist generation, and manifest commits.
- `cache.py` implements the 23 hours 30 minutes freshness checks and atomic cache writes.
- `http_client.py` applies the required project proxy to wiki, audio, MusicBrainz, and other runtime requests, with timeouts and configurable transport retries.
- `main.py` runs the stages in order, forwards options, and stops when a stage returns an error.
- `project_paths.py` calculates the shared XDG cache paths.

## Output, migration, and subsequent runs

- **Tagging changes the local Ogg's size and SHA-1.** Never compare a tagged file's current hash or size directly with the wiki's original-file metadata. Update decisions use `OSRS_WIKI_SOURCE_SHA1` instead.
- For a missing file or remote update, `audio_downloader.py` first writes original bytes to `NAME.ogg.part` and verifies their size and SHA-1. `audio_tagger.py` then applies and verifies tags on that temporary file as a separate step. Only after both succeed does `audio_updater.py` atomically promote it to the album destination.
- A managed file with the current source SHA-1 is skipped when its tags are current, without a rewrite or audio request. Metadata-only changes are tagged locally. A different source SHA-1 causes one verified download and atomic replacement.
- Flat managed version 1/2 files are validated by `OSRS_WIKI_SOURCE_SHA1`; eligible legacy files are validated by their original SHA-1 and size. Album copies are staged, tagged, and verified locally with **zero audio requests**. The flat file is removed only after every destination verifies. A mismatch is a preserved conflict and produces a nonzero final status.
- Multi-album sources become independent real files with one `ALBUM`, release ID, and position per copy. All copies share at most one verified download. Staging, backup, promotion, verification, and rollback protect existing destinations.
- Unmanaged, invalid, incomplete, or unsupported managed files are not silently overwritten. Download size/SHA-1 failures and tagging/promotion failures preserve originals and clean up temporary files.
- Correctly tagged files are not rewritten, so their mtime remains unchanged. A later run retries failed local work without re-downloading unchanged audio.
- After all audio succeeds, only unchanged, content-hash-matching destinations recorded in the previous manifest are eligible for stale cleanup. The cache manifest and UTF-8 relative-path playlist are written atomically. A legacy `.osrs-wiki-manifest.json` in the output root is read for one final cleanup pass and removed only after the version 2 cache manifest is safely written. `All OSRS Music.m3u8` contains one primary path per distinct source, sorted by case-insensitive Unicode final `TITLE`, then original title and filename; multi-album sources use their first wiki album path.
- API errors, update conflicts, HTTP errors, hash/size mismatches, and tagging failures produce useful diagnostics and a nonzero final status where appropriate. Missing albums remain visibly unresolved in reports/metadata and in the aggregate gap summary. Missing artists, uncertain releases, and omitted positions are reported.

The summary distinguishes `downloaded`, `updated`, `locally tagged`, `locally copied`, `migrated`, `skipped`, and `failed` destinations. With the current 868 sources, the expected layout is 11 album directories, 870 real audio files, and 868 playlist entries.

## Project files

| Path | Purpose |
| --- | --- |
| `run.sh` | Proxy verification, dependency setup, and pipeline execution |
| `systemd/` | Instance service and daily timer templates |
| `proxy.sh` | Project proxy configuration and credential |
| `requirements.txt` | Pinned Python dependencies |
| `main.py` | Scraper/downloader pipeline |
| `scrape.py` | Music-page link retrieval and scrape caching |
| `download.py` | Downloader CLI and orchestration |
| `audio_metadata.py` | Imageinfo/SHA-1 resolution, track enrichment, and metadata caching |
| `track_metadata.py` | Category discovery and Infobox Music parsing |
| `musicbrainz.py` | Conservative release matching and lookup caching |
| `musicbrainz_overrides.py` | Validated manual per-song release assignments |
| `musicbrainz_overrides.json` | Compact reviewed album/release groups, including multi-release songs |
| `audio_downloader.py` | Request pacing and verified temporary transfers; no tagging or promotion |
| `audio_tagger.py` | Verified Vorbis comments and atomic local tagging |
| `audio_updater.py` | Update decisions, album copies, flat migration, and rollback |
| `output_layout.py` | Safe album paths, playlist ordering, and manifest cleanup |
| `cache.py` | Cache TTL and atomic writes |
| `errors.py` | Shared download exception |
| `project_paths.py` | Shared XDG cache-path calculation |
| `http_client.py` | Shared proxied HTTP client |
| `tests/` | Mocked offline tests |

## Tests and syntax checks

After `run.sh` has prepared `.venv`:

```sh
.venv/bin/python -m unittest discover -s tests -v
.venv/bin/python -m py_compile main.py scrape.py download.py audio_metadata.py audio_downloader.py audio_tagger.py audio_updater.py output_layout.py track_metadata.py musicbrainz.py musicbrainz_overrides.py cache.py errors.py project_paths.py http_client.py
```

The tests use mocked wiki/MusicBrainz responses, temporary cache directories, and embedded real Ogg Vorbis fixtures. They cover title-only MusicBrainz positions and manual lookups, cache migration, ambiguous mappings, sanitized paths, output-root confinement, multi-album copies, flat migration, manifest cleanup, alphabetical playlists, conflicts, atomic rollback and backup preservation, no-op mtimes, and SHA-1 updates without requiring live MusicBrainz access.

## Proxy credential

`proxy.sh` contains the project's proxy credential. `run.sh` disables shell tracing before sourcing it. Keep the credential private and leave shell tracing disabled when working with `proxy.sh`.
