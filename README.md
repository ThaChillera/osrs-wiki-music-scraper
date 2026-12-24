# OSRS Wiki Music Scraper

This project downloads the OGG music files linked from the [OSRS wiki Music page](https://oldschool.runescape.wiki/w/Music) into `output/`.

## Run the complete pipeline

From the project directory:

```sh
./run.sh
```

`run.sh` handles the complete workflow:

1. Sources `proxy.sh` and checks that `MY_SOCKS_PROXY_URL` uses `socks5://` or `socks5h://`.
2. Compares direct and proxied public-IP addresses to verify the proxy connection.
3. Creates `.venv` when its Python or pip is unavailable, then installs the pinned packages from `requirements.txt`.
4. Runs `main.py`, which executes `scrape.py` followed by `download.py`.

The script uses `.venv/bin/python` directly, so virtualenv activation is unnecessary. It requires Python 3.10 or newer, `curl`, and the project's `proxy.sh`.

## Pipeline stages

- `scrape.py` calls the wiki API's `action=parse` endpoint, selects the Music page's OGG File links, and atomically writes `ogg_urls.txt`.
- `download.py` calls `action=query` with `prop=imageinfo` in batches of 50 File titles. It resolves direct audio URLs, follows redirect chains with cycle and hop-limit protection, and downloads the files.
- `wiki_client.py` applies the project proxy to every API and audio request, with timeouts and bounded retries.
- `main.py` runs the stages in order and stops when a stage returns an error.

## Output and subsequent runs

- `ogg_urls.txt` contains the scraped File-page links.
- `output/` contains the downloaded OGG files, named from their final image URLs.
- Each download starts as `NAME.ogg.part` and moves to `NAME.ogg` after its size matches the wiki metadata.
- Running `./run.sh` again skips existing files whose sizes match the current metadata.
- For an existing file with a different size, inspect or move that file and run `./run.sh` again.
- API errors, missing metadata, HTTP errors, and size mismatches produce a nonzero exit status.

## Project files

| Path | Purpose |
| --- | --- |
| `run.sh` | Proxy verification, dependency setup, scraping, and downloading |
| `proxy.sh` | Project proxy configuration and credential |
| `requirements.txt` | Pinned Python dependencies |
| `main.py` | Scraper/downloader pipeline |
| `scrape.py` | Music-page link retrieval |
| `download.py` | Metadata resolution and audio downloads |
| `wiki_client.py` | Shared proxied HTTP client |
| `tests/` | Mocked offline tests |
| `ogg_urls.txt` | Generated scrape output |
| `output/` | Generated audio library |

## Tests and syntax checks

After `run.sh` has prepared `.venv`:

```sh
.venv/bin/python -m unittest discover -s tests -v
.venv/bin/python -m py_compile main.py scrape.py download.py wiki_client.py
```

The tests use mocked HTTP responses.

## Proxy credential

`proxy.sh` contains the project's proxy credential. `run.sh` disables shell tracing before sourcing it. Keep the credential private and leave shell tracing disabled when working with `proxy.sh`.
