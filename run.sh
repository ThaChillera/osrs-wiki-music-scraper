#!/usr/bin/env bash

# Keep proxy credentials out of shell traces.
set +x
set -euo pipefail

PROJECT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
cd "$PROJECT_DIR"

if [[ $# -lt 1 || -z "${1:-}" ]]; then
    echo "Usage: $0 OUTPUT_DIR [--refresh] [--download-delay SECONDS]" >&2
    exit 2
fi
OUTPUT_DIR=$1
shift

if ! command -v python >/dev/null 2>&1; then
    echo "Python 3.10 or newer is required." >&2
    exit 1
fi
if ! python -c 'import sys; sys.exit(sys.version_info < (3, 10))'; then
    echo "Python 3.10 or newer is required." >&2
    exit 1
fi
if ! command -v curl >/dev/null 2>&1; then
    echo "curl is required for proxy verification." >&2
    exit 1
fi
if [[ ! -f proxy.sh ]]; then
    echo "proxy.sh is missing from the project directory." >&2
    exit 1
fi

source proxy.sh
if [[ -z "${MY_SOCKS_PROXY_URL:-}" ]]; then
    echo "proxy.sh did not export MY_SOCKS_PROXY_URL." >&2
    exit 1
fi
case "$MY_SOCKS_PROXY_URL" in
    socks5://*|socks5h://*) ;;
    *)
        echo "MY_SOCKS_PROXY_URL must use socks5:// or socks5h://." >&2
        exit 1
        ;;
esac

echo "Verifying the project proxy..."
if ! direct_ip=$(curl --fail --silent --max-time 20 https://api.ipify.org 2>/dev/null); then
    echo "The direct public-IP check failed." >&2
    exit 1
fi
if ! proxied_ip=$(curl --fail --silent --max-time 20 --proxy "$MY_SOCKS_PROXY_URL" https://api.ipify.org 2>/dev/null); then
    echo "The proxied public-IP check failed. Check proxy.sh and the proxy connection." >&2
    exit 1
fi
if [[ -z "$direct_ip" || -z "$proxied_ip" || "$direct_ip" == "$proxied_ip" ]]; then
    echo "Proxy verification failed: the direct and proxied public IP addresses match." >&2
    exit 1
fi
echo "Proxy verification passed."

if [[ ! -x .venv/bin/python ]] || ! .venv/bin/python -c 'import pip' >/dev/null 2>&1; then
    echo "Creating the project virtualenv..."
    python -m venv --clear .venv
fi

echo "Installing the pinned project dependencies..."
.venv/bin/python -m pip install --disable-pip-version-check -r requirements.txt

echo "Running the scraper and downloader..."
export PYTHONUNBUFFERED=1
.venv/bin/python main.py "$OUTPUT_DIR" "$@"
