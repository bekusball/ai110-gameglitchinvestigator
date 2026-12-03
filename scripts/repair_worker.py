"""Process the local repair queue, with paid AI investigations enabled by --live."""

import argparse
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import sys
from threading import Event

from repair.ai_provider import OpenAIGameProvider, ProviderError
from repair.investigation import RepairProvider
from repair.jobs import RepairQueue
from repair.preview_worker import run_preview_loop, worker_lock
from repair.previews import DEFAULT_LOCAL_ROOT
from repair.queue_log import configure_queue_logging
from repair.storage import ReportStore, StorageBusyError, StorageError
from repair.verification import VerificationStore
from repair.worker import process_one


_POLL_SECONDS = 2


def _run_investigations(
    queue: RepairQueue, provider_factory: Callable[[], RepairProvider] | None, *,
    stop: Event, once: bool = False, show_payloads: bool = False, local_root: Path = DEFAULT_LOCAL_ROOT,
) -> None:
    while not stop.is_set():
        try:
            claimed = process_one(queue, show_payloads=show_payloads, provider_factory=provider_factory,
                                  local_root=local_root)
        except StorageBusyError:
            if once:
                raise
            claimed = False
        if once:
            print("Handled one investigation claim." if claimed else "No investigation job is ready.")
            return
        if not claimed:
            stop.wait(_POLL_SECONDS)


def _run_live_worker(
    queue: RepairQueue, verification: VerificationStore, provider_factory: Callable[[], RepairProvider], *,
    stop: Event, show_payloads: bool = False, local_root: Path = DEFAULT_LOCAL_ROOT,
) -> None:
    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="repair-preview") as executor:
        preview = executor.submit(run_preview_loop, verification, stop, poll_seconds=_POLL_SECONDS,
                                  local_root=local_root)
        preview.add_done_callback(lambda _: stop.set())
        try:
            _run_investigations(queue, provider_factory, stop=stop, show_payloads=show_payloads,
                                local_root=local_root)
        finally:
            stop.set()
        try:
            preview.result()
        except Exception as error:
            raise StorageError(f"Preview worker stopped unexpectedly ({type(error).__name__}).") from error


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
            stop = Event()
            if not args.once:
                mode = "live" if args.live else "simulated"
                print(f"Repair worker polling for {mode} investigations. Press Ctrl+C to stop.", flush=True)
            if provider_factory is not None and not args.once:
                _run_live_worker(queue, VerificationStore(reports), provider_factory, stop=stop,
                                 show_payloads=args.show_payloads)
            else:
                _run_investigations(queue, provider_factory, stop=stop, once=args.once,
                                    show_payloads=args.show_payloads)
            return 0
    except (OSError, StorageError, ProviderError) as error:
        print(str(error), file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nRepair worker stopped.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
