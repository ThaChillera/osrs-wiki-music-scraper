"""Run the API scraper and downloader as separate pipeline stages."""

import subprocess
import sys


def run_stage(script):
    print(f"Running {script}...", flush=True)
    subprocess.run([sys.executable, script], check=True)


def main():
    run_stage("scrape.py")
    run_stage("download.py")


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
