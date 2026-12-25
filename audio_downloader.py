"""Pacers, bounded retries, and verified temporary transfers for OGG audio."""

import argparse
import hashlib
import math
import time
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import requests

from errors import DownloadError

DEFAULT_DOWNLOAD_DELAY = 0.25
DOWNLOAD_TIMEOUT = (10, 120)
MAX_AUDIO_ATTEMPTS = 5
MAX_AUDIO_REDIRECTS = 5
RETRY_BACKOFF_FACTOR = 0.5
RETRY_STATUS_CODES = frozenset({429, 500, 502, 503, 504})
REDIRECT_STATUS_CODES = frozenset({301, 302, 303, 307, 308})


def non_negative_float(value):
    """Argparse type for finite, non-negative numeric options."""
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise argparse.ArgumentTypeError("must be a number") from exc
    if not math.isfinite(number) or number < 0:
        raise argparse.ArgumentTypeError("must be a finite, non-negative number")
    return number


class RequestPacer:
    """Space request start times by a configurable minimum interval."""

    def __init__(self, delay, clock=time.monotonic, sleeper=time.sleep):
        if not math.isfinite(delay) or delay < 0:
            raise ValueError("delay must be a finite, non-negative number")
        self.delay = delay
        self._clock = clock
        self._sleeper = sleeper
        self._last_request_at = None

    def wait(self):
        """Sleep until the next request may start, then record its start."""
        now = self._clock()
        if self._last_request_at is not None:
            remaining = self.delay - (now - self._last_request_at)
            if remaining > 0:
                self._sleeper(remaining)
        self._last_request_at = self._clock()


def _remove_temporary_file(path):
    try:
        path.unlink()
    except OSError:
        pass


def _retry_delay(attempt, retry_after):
    backoff = RETRY_BACKOFF_FACTOR * (2**attempt)
    if retry_after is None:
        return backoff
    try:
        requested_delay = float(retry_after)
    except (TypeError, ValueError):
        return backoff
    if not math.isfinite(requested_delay) or requested_delay < 0:
        return backoff
    return max(backoff, requested_delay)


def download_to_temporary(session, audio, output_dir, pacer=None):
    """Download verified original bytes to ``NAME.ogg.part`` and return its path.

    This step only performs transfer and size/SHA-1 verification. It does not
    inspect the destination, apply tags, or promote the temporary file. The
    update coordinator owns those separate steps and final cleanup.
    """
    output_dir = Path(output_dir)
    expected_sha1 = audio.remote_sha1
    if (
        not isinstance(expected_sha1, str)
        or len(expected_sha1) != 40
        or any(character not in "0123456789abcdef" for character in expected_sha1)
    ):
        raise DownloadError(
            f"Download failed for {audio.filename}: invalid remote SHA-1 metadata."
        )

    output_dir.mkdir(parents=True, exist_ok=True)
    temporary = output_dir / (audio.filename + ".part")
    _remove_temporary_file(temporary)
    url = audio.url
    redirect_count = 0

    attempt = 0
    while True:
        retry_after = None
        last_request_error = None
        try:
            if pacer is not None:
                pacer.wait()
            with session.get(
                url,
                stream=True,
                timeout=DOWNLOAD_TIMEOUT,
                allow_redirects=False,
            ) as response:
                status = response.status_code
                location = response.headers.get("Location")

                if status in REDIRECT_STATUS_CODES and location:
                    if redirect_count >= MAX_AUDIO_REDIRECTS:
                        raise DownloadError(
                            f"Download failed for {audio.filename}: redirect limit"
                        )
                    url = urljoin(url, location)
                    parsed_redirect = urlsplit(url)
                    if parsed_redirect.scheme != "https" or not parsed_redirect.netloc:
                        raise DownloadError(
                            f"Download failed for {audio.filename}: unsafe redirect"
                        )
                    redirect_count += 1
                    continue

                if status in RETRY_STATUS_CODES and attempt + 1 < MAX_AUDIO_ATTEMPTS:
                    retry_after = response.headers.get("Retry-After")
                elif status != 200:
                    raise DownloadError(
                        f"Download failed for {audio.filename}: HTTP {status}"
                    )
                else:
                    digest = hashlib.sha1()
                    actual_size = 0
                    with temporary.open("wb") as output_file:
                        for chunk in response.iter_content(chunk_size=128 * 1024):
                            if chunk:
                                output_file.write(chunk)
                                digest.update(chunk)
                                actual_size += len(chunk)

                    if actual_size != audio.expected_size:
                        raise DownloadError(
                            f"Downloaded file {audio.filename} has size {actual_size}; "
                            f"expected {audio.expected_size}."
                        )
                    actual_sha1 = digest.hexdigest()
                    if actual_sha1 != expected_sha1:
                        raise DownloadError(
                            f"Downloaded file {audio.filename} has SHA-1 {actual_sha1}; "
                            f"expected {expected_sha1}."
                        )
                    return temporary
        except DownloadError:
            _remove_temporary_file(temporary)
            raise
        except requests.RequestException as exc:
            last_request_error = exc
        except OSError as exc:
            _remove_temporary_file(temporary)
            raise DownloadError(
                f"Download failed for {audio.filename} ({type(exc).__name__})."
            ) from exc

        # Retry statuses and transport errors arrive here after their response
        # has closed. Every new attempt passes through the pacer again.
        _remove_temporary_file(temporary)
        if attempt + 1 >= MAX_AUDIO_ATTEMPTS:
            if last_request_error is not None:
                raise DownloadError(
                    f"Download failed for {audio.filename} "
                    f"({type(last_request_error).__name__})."
                ) from last_request_error
            raise DownloadError(
                f"Download failed for {audio.filename}: attempt limit"
            )
        time.sleep(_retry_delay(attempt, retry_after))
        attempt += 1

    raise DownloadError(f"Download failed for {audio.filename}: attempt limit")
