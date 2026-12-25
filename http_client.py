"""Shared, proxy-enforcing HTTP client for all project requests."""

import os
from urllib.parse import urlsplit

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

API_URL = "https://oldschool.runescape.wiki/api.php"
USER_AGENT = "osrs-wiki-music-scraper/2.0 (MediaWiki API client)"
DEFAULT_TIMEOUT = (10, 60)


class HttpClientError(RuntimeError):
    """Raised when a proxied client cannot be configured or queried."""


def create_session(retry_total=4):
    """Create a proxied session with a configurable transport retry limit."""
    if (
        not isinstance(retry_total, int)
        or isinstance(retry_total, bool)
        or retry_total < 0
    ):
        raise ValueError("retry_total must be a non-negative integer")

    proxy_url = os.environ.get("MY_SOCKS_PROXY_URL")
    if not proxy_url:
        raise HttpClientError(
            "MY_SOCKS_PROXY_URL is not set. Run 'source proxy.sh' from the "
            "repository root before running the scraper or downloader."
        )

    try:
        parsed_proxy = urlsplit(proxy_url)
        # Accessing port validates it without including the URL in errors.
        parsed_proxy.port
    except ValueError as exc:
        raise HttpClientError("MY_SOCKS_PROXY_URL is not a valid proxy URL.") from exc

    if parsed_proxy.scheme.lower() not in {"socks5", "socks5h"} or not parsed_proxy.hostname:
        raise HttpClientError(
            "MY_SOCKS_PROXY_URL must use socks5:// or socks5h:// and include a host."
        )

    session = requests.Session()
    session.trust_env = False
    session.proxies.update({"http": proxy_url, "https": proxy_url})
    session.headers.update({"User-Agent": USER_AGENT})

    transport_retries_enabled = retry_total > 0
    retry = Retry(
        total=retry_total,
        connect=retry_total,
        read=retry_total,
        status=retry_total,
        backoff_factor=0.5,
        status_forcelist=(
            (429, 500, 502, 503, 504) if transport_retries_enabled else ()
        ),
        allowed_methods=frozenset({"GET"}),
        respect_retry_after_header=transport_retries_enabled,
        raise_on_status=transport_retries_enabled,
    )
    adapter = HTTPAdapter(max_retries=retry)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    return session


def get_json(session, params):
    """Call the MediaWiki API and return a validated JSON object."""
    try:
        with session.get(
            API_URL, params=params, timeout=DEFAULT_TIMEOUT
        ) as response:
            response.raise_for_status()
            payload = response.json()
    except requests.RequestException as exc:
        # Do not include the original exception text: proxy errors can contain
        # proxy connection details. The chained exception remains available to
        # debuggers without printing credentials in normal command output.
        raise HttpClientError(
            f"Wiki API request failed ({type(exc).__name__})."
        ) from exc
    except ValueError as exc:
        raise HttpClientError("Wiki API returned invalid JSON.") from exc

    if not isinstance(payload, dict):
        raise HttpClientError("Wiki API returned an unexpected JSON value.")

    if "error" in payload:
        error = payload["error"]
        if isinstance(error, dict):
            code = error.get("code", "unknown")
            info = error.get("info", "No error details supplied.")
            raise HttpClientError(f"Wiki API error {code}: {info}")
        raise HttpClientError("Wiki API returned an unspecified error.")

    return payload
