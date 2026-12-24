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

if ! command -v curl >/dev/null 2>&1; then
    echo "curl is required for proxy verification." >&2
    exit 1
fi
if [[ ! -f proxy.sh ]]; then
    echo "proxy.sh is missing from the project directory." >&2
    exit 1
fi

VENV_PYTHON=.venv/bin/python
venv_ready() {
    [[ -x "$VENV_PYTHON" ]] && "$VENV_PYTHON" -c \
        'import sys, pip; sys.exit(sys.version_info < (3, 10))' \
        >/dev/null 2>&1
}

if ! venv_ready; then
    SYSTEM_PYTHON=
    for candidate in python3 python; do
        if command -v "$candidate" >/dev/null 2>&1 && \
            "$candidate" -c 'import sys; sys.exit(sys.version_info < (3, 10))' \
            >/dev/null 2>&1; then
            SYSTEM_PYTHON=$(command -v "$candidate")
            break
        fi
    done
    if [[ -z "$SYSTEM_PYTHON" ]]; then
        echo "Python 3.10 or newer with pip is required." >&2
        echo "Checked .venv/bin/python, python3, and python on PATH." >&2
        echo "Create .venv with a suitable Python and rerun." >&2
        exit 1
    fi
    echo "Creating the project virtualenv..."
    "$SYSTEM_PYTHON" -m venv --clear .venv
fi

if ! venv_ready; then
    echo "The project virtualenv does not provide Python 3.10 or newer with pip." >&2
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

echo "Installing the pinned project dependencies..."
"$VENV_PYTHON" -m pip install --disable-pip-version-check -r requirements.txt

echo "Running the scraper and downloader..."
export PYTHONUNBUFFERED=1
"$VENV_PYTHON" main.py "$OUTPUT_DIR" "$@"
