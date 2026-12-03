"""Run persistent control scans from the same working directory as the API."""

import argparse
import logging
from time import sleep

from app.services.monitor_jobs import scan_due


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    if args.once:
        scan_due()
        return
    while True:
        try:
            scan_due()
        except Exception as error:
            logging.error("Monitor scan failed (%s). Retrying on schedule.", type(error).__name__)
        sleep(15)


if __name__ == "__main__":
    main()
