# Repository instructions

## Setup and commands

- Run from the repository root: both scripts resolve `ogg_urls.txt` and `output/` relative to the current working directory, not the script location.
- Install the pinned dependencies in an isolated environment:
  ```sh
  python -m venv .venv
  source .venv/bin/activate
  python -m pip install -r requirements.txt
  ```
- Keep the virtualenv activated when running `python main.py`. It launches both stages as `subprocess.run(["python", ...])`, so invoking `.venv/bin/python main.py` without activation can run the children with system Python.
- `python main.py` runs the scraper and then the downloader. Use `python scrape.py` or `python download.py` to run only one stage.

## Required proxy usage

- **Proxy usage is required for every runtime outbound request**, including OSRS wiki pages, APIs and audio downloads; MusicBrainz search and release-detail requests; and manual verification of any of these services. This applies to Python `requests` sessions, `curl`, and any future client. Do not fall back to a direct connection if the proxy fails.
- The only intentional direct request is the public-IP baseline check used to verify the proxy. It must not retrieve project data. Every actual project retrieval, including MusicBrainz, must use the proxy.
- From the repository root, run `source proxy.sh` and explicitly pass `MY_SOCKS_PROXY_URL` to every client (for example, `curl --proxy "$MY_SOCKS_PROXY_URL" ...`). Sourcing alone does not enable the commented `HTTP_PROXY`/`HTTPS_PROXY` assignments or configure Python's `requests`.
- Live MusicBrainz clients must use the shared proxy-enforcing session factory in `http_client.py` or configure the same explicit SOCKS proxy themselves. Bare `requests.Session()` / `requests.get()` calls are not permitted for live project requests.
- Preserve the shell-safe quoting in `proxy.sh`; its literal credential contains shell-significant characters. Never print the proxy URL or credential.
- Before live retrieval, verify that direct and proxied public-IP checks return different addresses. Stop and diagnose the proxy if the proxied check fails or returns the direct address.

## Pipeline behavior and side effects

- `scrape.py` fetches the live OSRS wiki Music page, keeps links ending in `.ogg`, and **overwrites** `ogg_urls.txt`.
- `download.py` reads that file, resolves each wiki File page to an `/images/...ogg` URL, and writes audio under `output/`. Its skip check uses the input link's basename, while the saved name comes from the final download URL; preserve that distinction when changing resume logic.
- Importing `download.py` executes the download loop because it has no main guard. Do not import it from tests or helper modules without first refactoring that side effect.
- `main.py` does not check either child process's exit status and starts the downloader even if scraping fails. A zero exit status from the full pipeline does not prove both stages succeeded.
- `ogg_urls.txt` and `output/` are generated artifacts, and there is no root `.gitignore`; avoid committing regenerated lists or downloaded audio unintentionally.

## Verification

- No automated tests, lint/format configuration, or CI workflows are present. At minimum run:
  ```sh
  python -m py_compile main.py scrape.py download.py
  ```
  The existing regex at `download.py:42` currently emits a `SyntaxWarning` for invalid escape sequences.
- Full-pipeline verification performs live wiki requests and rewrites generated files. Use focused tests with mocked `requests.get` responses for behavior changes rather than repeatedly running the full downloader.

## Sensitive file

- `proxy.sh` contains a hard-coded proxy credential; do not print, copy, or commit it elsewhere. Sourcing exports `MY_SOCKS_PROXY_URL`, but the standard `HTTP_PROXY`/`HTTPS_PROXY` assignments remain commented out and must still be configured explicitly on each client.
