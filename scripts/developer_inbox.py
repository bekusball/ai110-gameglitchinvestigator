"""Inspect reports and review validated repairs with a private developer key."""

import argparse
from getpass import GetPassWarning, getpass
import json
import sys
import warnings

from repair.developer import (
    DeveloperCredentialError, DeveloperReportService, InvalidDeveloperKeyError,
    ReviewError, initialize_developer_key,
)
from repair.storage import StorageError


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("init", help="Create a developer key and display it once.")
    commands.add_parser("list", help="List all saved report summaries, newest first.")
    show = commands.add_parser("show", help="Read one report and its diagnostic snapshot.")
    show.add_argument("report_id", help="The report ID from the inbox.")
    for action in ("approve", "reject"):
        command = commands.add_parser(action, help=f"Record a decision to {action} a player-confirmed candidate.")
        command.add_argument("report_id", help="The report ID from the inbox.")
    args = parser.parse_args(argv)

    if args.command == "init":
        try:
            key = initialize_developer_key()
        except DeveloperCredentialError as error:
            print(str(error), file=sys.stderr)
            return 1
        print("Save this private developer key. It will not be shown again:")
        print(key)
        return 0

    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", GetPassWarning)
            key = getpass("Developer key: ")
    except (EOFError, GetPassWarning, OSError):
        print("Use an interactive terminal to enter your developer key privately.", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nDeveloper inbox cancelled.", file=sys.stderr)
        return 130

    try:
        service = DeveloperReportService()
        if args.command == "list":
            result = service.list_reports(key)
        elif args.command == "show":
            result = service.get_report(key, args.report_id)
        else:
            decision = "approved" if args.command == "approve" else "rejected"
            result = service.record_decision(key, args.report_id, decision)
    except (DeveloperCredentialError, InvalidDeveloperKeyError, StorageError, ReviewError) as error:
        print(str(error), file=sys.stderr)
        return 1
    except ValueError:
        print("Report unavailable.", file=sys.stderr)
        return 1
    if result is None:
        print("Report unavailable.", file=sys.stderr)
        return 1

    # JSON escapes terminal control characters in untrusted player text.
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
