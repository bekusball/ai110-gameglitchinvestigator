"""Process the local queue using a simulated repair adapter."""

import argparse
from pathlib import Path
import sys
from time import sleep

from repair.jobs import RepairQueue
from repair.queue_log import configure_queue_logging
from repair.storage import ReportStore, StorageBusyError, StorageError
from repair.worker import process_one


_POLL_SECONDS = 2


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--once", action="store_true", help="Recover expired claims and process at most one ready job.")
    parser.add_argument("--database", type=Path, help="Use an explicit local SQLite database (defaults to game storage).")
    parser.add_argument("--show-payloads", action="store_true", help="Include frozen gameplay snapshots in console logs.")
    args = parser.parse_args(argv)
    configure_queue_logging()

    try:
        queue = RepairQueue(ReportStore(args.database))
        if not args.once:
            print("Repair worker polling for simulated investigations. Press Ctrl+C to stop.", flush=True)
        while True:
            try:
                claimed = process_one(queue, show_payloads=args.show_payloads)
            except StorageBusyError:
                if args.once:
                    raise
                sleep(_POLL_SECONDS)
                continue
            if args.once:
                print("Handled one investigation claim." if claimed else "No investigation job is ready.")
                return 0
            if not claimed:
                sleep(_POLL_SECONDS)
    except StorageError as error:
        print(str(error), file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nRepair worker stopped.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
