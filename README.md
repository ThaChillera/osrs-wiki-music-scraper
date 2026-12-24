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
- `--refresh` bypasses and replaces both caches before downloading.

`run.sh` sources `proxy.sh`, verifies the proxy with direct and proxied public-IP checks, prepares `.venv`, installs `requirements.txt`, and runs `main.py`. It uses an existing valid `.venv/bin/python` first, so virtualenv activation and a system Python on `PATH` are unnecessary. Only virtualenv creation searches for `python3` or `python`. Python 3.10 or newer and `curl` are required. Omitting `OUTPUT_DIR` produces a usage error before proxy or network steps.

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
- Resolved metadata: `$XDG_CACHE_HOME/osrs-wiki-scraper/metadata.json`.

When `XDG_CACHE_HOME` is unset or empty, the base directory is `~/.cache`.

Both caches have a **23 hours 30 minutes TTL** (84,600 seconds) based on their file modification times:

- A fresh cache supplies the scrape list and metadata without wiki API requests.
- Existing audio files are size-checked and skipped. Missing files use the cached direct URLs.
- Metadata is accepted only when its saved title list and complete ordered record list exactly match the current scrape. Alias records are deduplicated for transfer.
- The scrape file starts with a versioned URL-count header. Missing headers, count mismatches, truncation, and invalid URLs cause a cache refresh.
- After 23 hours 30 minutes, the next pipeline run refreshes the caches automatically. This matches the shortest interval between daily timer runs with the randomized delay.
- `--refresh` refreshes both caches immediately. Newly added or changed wiki tracks can wait until the TTL expires or `--refresh` is used.

With the current 868 titles, a fresh uncached pipeline uses 1 scrape request, 18 metadata requests, and one request per missing audio file. A repeat within the TTL with every file present uses no wiki requests.

Audio files are written to the required `OUTPUT_DIR` argument.

## Project modules

- `scrape.py` retrieves and caches the Music page's OGG File links.
- `audio_metadata.py` parses File titles, resolves imageinfo in batches of 50, consumes API continuation responses, batches redirect follow-ups across initial batches, and reads/writes complete metadata cache data.
- `audio_downloader.py` paces every audio attempt, including bounded retries and HTTPS redirects, and writes files atomically. The CLI gives audio a session with transport retries disabled so these attempts remain paced.
- `download.py` provides the downloader CLI and coordinates cache use, metadata resolution, and transfers.
- `cache.py` implements the 23 hours 30 minutes freshness checks and atomic cache writes.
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
| `systemd/` | Instance service and daily timer templates |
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
