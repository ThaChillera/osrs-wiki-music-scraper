"""Run the API scraper and downloader as separate pipeline stages."""

import argparse
import subprocess
import sys

from audio_downloader import DEFAULT_DOWNLOAD_DELAY, non_negative_float


def run_stage(script, *args):
    print(f"Running {script}...", flush=True)
    subprocess.run([sys.executable, script, *args], check=True)


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Scrape OSRS wiki music links and download the audio."
    )
    parser.add_argument(
        "output_dir",
        metavar="OUTPUT_DIR",
        help="directory in which downloaded OGG files are stored",
    )
    parser.add_argument(
        "--refresh",
        action="store_true",
        help="refresh the one-day scrape and metadata caches",
    )
    parser.add_argument(
        "--download-delay",
        type=non_negative_float,
        default=DEFAULT_DOWNLOAD_DELAY,
        metavar="SECONDS",
        help=(
            "minimum delay between audio request starts "
            f"(default: {DEFAULT_DOWNLOAD_DELAY})"
        ),
    )
    args = parser.parse_args(argv)

    scrape_args = ["--refresh"] if args.refresh else []
    run_stage("scrape.py", *scrape_args)

    download_args = [
        args.output_dir,
        "--download-delay",
        str(args.download_delay),
    ]
    if args.refresh:
        download_args.append("--refresh")
    run_stage("download.py", *download_args)


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as exc:
        print(
            f"Pipeline stage failed with exit status {exc.returncode}; "
            "subsequent stages were not run.",
            file=sys.stderr,
        )
        sys.exit(exc.returncode or 1)
