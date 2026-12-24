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
- `--refresh` bypasses and replaces both one-day caches before downloading.

`run.sh` sources `proxy.sh`, verifies the proxy with direct and proxied public-IP checks, prepares `.venv`, installs `requirements.txt`, and runs `main.py`. It uses `.venv/bin/python` directly, so virtualenv activation is unnecessary. Python 3.10 or newer and `curl` are required. Omitting `OUTPUT_DIR` produces a usage error before proxy or network steps.

## One-day caches

The scraper and downloader share `project_paths.py` to locate these files:

- Scrape list: `$XDG_CACHE_HOME/osrs-wiki-scraper/ogg_urls.txt`.
- Resolved metadata: `$XDG_CACHE_HOME/osrs-wiki-scraper/metadata.json`.

When `XDG_CACHE_HOME` is unset or empty, the base directory is `~/.cache`.

Both caches have a **24-hour TTL** based on their file modification times:

- A fresh cache supplies the scrape list and metadata without wiki API requests.
- Existing audio files are size-checked and skipped. Missing files use the cached direct URLs.
- Metadata is accepted only when its saved title list and complete ordered record list exactly match the current scrape. Alias records are deduplicated for transfer.
- The scrape file starts with a versioned URL-count header. Missing headers, count mismatches, truncation, and invalid URLs cause a cache refresh.
- After 24 hours, the next pipeline run refreshes the caches automatically.
- `--refresh` refreshes both caches immediately. Newly added or changed wiki tracks can wait until the TTL expires or `--refresh` is used.

With the current 868 titles, a fresh uncached pipeline uses 1 scrape request, 18 metadata requests, and one request per missing audio file. A repeat within the TTL with every file present uses no wiki requests.

Audio files are written to the required `OUTPUT_DIR` argument.

## Project modules

- `scrape.py` retrieves and caches the Music page's OGG File links.
- `audio_metadata.py` parses File titles, resolves imageinfo in batches of 50, consumes API continuation responses, batches redirect follow-ups across initial batches, and reads/writes complete metadata cache data.
- `audio_downloader.py` paces every audio attempt, including bounded retries and HTTPS redirects, and writes files atomically. The CLI gives audio a session with transport retries disabled so these attempts remain paced.
- `download.py` provides the downloader CLI and coordinates cache use, metadata resolution, and transfers.
- `cache.py` implements the 24-hour freshness checks and atomic cache writes.
- `wiki_client.py` applies the project proxy to every API and audio request, with timeouts and configurable transport retries.
- `main.py` runs the stages in order, forwards options, and stops when a stage returns an error.
- `project_paths.py` calculates the shared XDG cache paths.

## Output and subsequent runs

- Each download starts as `NAME.ogg.part` inside `OUTPUT_DIR` and moves to `NAME.ogg` after its size matches the metadata.
- Running the same command again skips existing files whose sizes match the active metadata.
- For an existing file with a different size, inspect or move that file and run the same command again.
- API errors, missing metadata, HTTP errors, and size mismatches produce a nonzero exit status.

## Project files

| Path | Purpose |
| --- | --- |
| `run.sh` | Proxy verification, dependency setup, and pipeline execution |
| `proxy.sh` | Project proxy configuration and credential |
| `requirements.txt` | Pinned Python dependencies |
| `main.py` | Scraper/downloader pipeline |
| `scrape.py` | Music-page link retrieval and scrape caching |
| `download.py` | Downloader CLI and orchestration |
| `audio_metadata.py` | Imageinfo resolution and metadata caching |
| `audio_downloader.py` | Request pacing and atomic audio transfers |
| `cache.py` | Cache TTL and atomic writes |
| `errors.py` | Shared download exception |
| `project_paths.py` | Shared XDG cache-path calculation |
| `wiki_client.py` | Shared proxied HTTP client |
| `tests/` | Mocked offline tests |

## Tests and syntax checks

After `run.sh` has prepared `.venv`:

```sh
.venv/bin/python -m unittest discover -s tests -v
.venv/bin/python -m py_compile main.py scrape.py download.py audio_metadata.py audio_downloader.py cache.py errors.py project_paths.py wiki_client.py
```

The tests use mocked HTTP responses and temporary cache directories.

## Proxy credential

`proxy.sh` contains the project's proxy credential. `run.sh` disables shell tracing before sourcing it. Keep the credential private and leave shell tracing disabled when working with `proxy.sh`.
