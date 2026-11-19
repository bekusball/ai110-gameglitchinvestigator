"""Retrieve saved player reports from the terminal."""

import argparse
from getpass import GetPassWarning, getpass
import json
import sys
import warnings

from repair.reporting import InvalidRecoveryCodeError, ReportService
from repair.storage import ReportStore, StorageError


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report-id", help="Retrieve one report by ID instead of listing your history.")
    args = parser.parse_args(argv)

    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", GetPassWarning)
            code = getpass("Recovery code: ")
    except (EOFError, GetPassWarning, OSError):
        print("Use an interactive terminal to enter your recovery code privately.", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nReport retrieval cancelled.", file=sys.stderr)
        return 130

    try:
        service = ReportService(ReportStore())
        if args.report_id is None:
            result = service.list_reports(code)
        else:
            result = service.get_report(code, args.report_id)
    except InvalidRecoveryCodeError:
        print("Recovery code is invalid.", file=sys.stderr)
        return 1
    except ValueError:
        print("Report unavailable.", file=sys.stderr)
        return 1
    except StorageError:
        print("Could not read your reports. Try again in a moment.", file=sys.stderr)
        return 1

    if result is None:
        print("Report unavailable.", file=sys.stderr)
        return 1

    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
