"""Process the local repair queue, with paid AI investigations enabled by --live."""

import argparse
import os
from pathlib import Path
import sys
from time import sleep

from repair.ai_provider import OpenAIGameProvider, ProviderError
from repair.jobs import RepairQueue
from repair.preview_worker import process_preview, reconcile_previews, worker_lock
from repair.queue_log import configure_queue_logging
from repair.storage import ReportStore, StorageBusyError, StorageError
from repair.verification import VerificationStore
from repair.worker import process_one


_POLL_SECONDS = 2


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--once", action="store_true", help="Recover expired claims and process at most one ready job.")
    parser.add_argument("--database", type=Path, help="Use an explicit local SQLite database (defaults to game storage).")
    parser.add_argument("--show-payloads", action="store_true", help="Include frozen gameplay snapshots in console logs.")
    parser.add_argument("--live", action="store_true", help="Allow paid AI requests within each report's attempt budget.")
    args = parser.parse_args(argv)
    configure_queue_logging()

    try:
        provider_factory = None
        if args.live:
            def provider_factory():
                return OpenAIGameProvider(os.environ.get("OPENAI_API_KEY", ""))

            provider_factory().check_configuration()
        with worker_lock():
            reports = ReportStore(args.database)
            queue = RepairQueue(reports)
            verification = VerificationStore(reports)
            if not args.once:
                mode = "live" if args.live else "simulated"
                print(f"Repair worker polling for {mode} investigations. Press Ctrl+C to stop.", flush=True)
            while True:
                try:
                    if args.live and not args.once:
                        reconcile_previews(verification)
                        if process_preview(verification):
                            continue
                    claimed = process_one(queue, show_payloads=args.show_payloads, provider_factory=provider_factory)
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
    except (OSError, StorageError, ProviderError) as error:
        print(str(error), file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nRepair worker stopped.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
