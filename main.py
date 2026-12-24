"""Run the API scraper and downloader as separate pipeline stages."""

import argparse
import subprocess
import sys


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
    args = parser.parse_args(argv)

    run_stage("scrape.py")
    run_stage("download.py", args.output_dir)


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
