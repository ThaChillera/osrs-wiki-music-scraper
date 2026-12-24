# OSRS Wiki Music Scraper

This project downloads the OGG music files linked from the [OSRS wiki Music page](https://oldschool.runescape.wiki/w/Music) into a command-line destination directory.

## Run the complete pipeline

From the project directory:

```sh
./run.sh output
```

`output` is the required `OUTPUT_DIR` argument. Replace it with the desired audio destination. Relative destinations resolve from the project directory.

`run.sh` handles the complete workflow:

1. Sources `proxy.sh` and checks that `MY_SOCKS_PROXY_URL` uses `socks5://` or `socks5h://`.
2. Compares direct and proxied public-IP addresses to verify the proxy connection.
3. Creates `.venv` when its Python or pip is unavailable, then installs the pinned packages from `requirements.txt`.
4. Runs `main.py` with `OUTPUT_DIR`, which executes `scrape.py` followed by `download.py OUTPUT_DIR`.

The script uses `.venv/bin/python` directly, so virtualenv activation is unnecessary. It requires Python 3.10 or newer, `curl`, and the project's `proxy.sh`. Omitting `OUTPUT_DIR` produces a usage error before proxy or network steps.

## Cache and audio locations

The scraper and downloader share `project_paths.py` to locate `ogg_urls.txt`:

- With `XDG_CACHE_HOME` set: `$XDG_CACHE_HOME/osrs-wiki-scraper/ogg_urls.txt`.
- With `XDG_CACHE_HOME` unset or empty: `~/.cache/osrs-wiki-scraper/ogg_urls.txt`.

Audio files are written to the required `OUTPUT_DIR` argument.

## Pipeline stages

- `scrape.py` calls the wiki API's `action=parse` endpoint, selects the Music page's OGG File links, and atomically writes the cache-file `ogg_urls.txt`.
- `download.py` reads that cache file, calls `action=query` with `prop=imageinfo` in batches of 50 File titles, resolves direct audio URLs, and downloads into `OUTPUT_DIR`.
- `wiki_client.py` applies the project proxy to every API and audio request, with timeouts and bounded retries.
- `main.py` runs the stages in order, forwards `OUTPUT_DIR`, and stops when a stage returns an error.

## Subsequent runs

- Each download starts as `NAME.ogg.part` inside `OUTPUT_DIR` and moves to `NAME.ogg` after its size matches the wiki metadata.
- Running the same `./run.sh OUTPUT_DIR` command again skips existing files whose sizes match the current metadata.
- For an existing file with a different size, inspect or move that file and run the same command again.
- API errors, missing metadata, HTTP errors, and size mismatches produce a nonzero exit status.

## Project files

| Path | Purpose |
| --- | --- |
| `run.sh` | Proxy verification, dependency setup, scraping, and downloading into `OUTPUT_DIR` |
| `proxy.sh` | Project proxy configuration and credential |
| `requirements.txt` | Pinned Python dependencies |
| `main.py` | Scraper/downloader pipeline with required `OUTPUT_DIR` |
| `scrape.py` | Music-page link retrieval into the XDG cache |
| `download.py` | Metadata resolution and audio downloads into `OUTPUT_DIR` |
| `project_paths.py` | Shared XDG cache-path calculation |
| `wiki_client.py` | Shared proxied HTTP client |
| `tests/` | Mocked offline tests |

## Tests and syntax checks

After `run.sh` has prepared `.venv`:

```sh
.venv/bin/python -m unittest discover -s tests -v
.venv/bin/python -m py_compile main.py scrape.py download.py project_paths.py wiki_client.py
```

The tests use mocked HTTP responses and temporary cache directories.

## Proxy credential

`proxy.sh` contains the project's proxy credential. `run.sh` disables shell tracing before sourcing it. Keep the credential private and leave shell tracing disabled when working with `proxy.sh`.
