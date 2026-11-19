"""Manual checkpoint: run save, then check in a separate process."""

import argparse
import json
from pathlib import Path
from uuid import uuid4

from game_state import new_round, submit_guess
from repair.diagnostics import capture_game_state, capture_snapshot, record_guess
from repair.storage import ReportStore, SubmissionConflictError


def save(directory):
    receipt_path = directory / "receipt.json"
    if receipt_path.exists():
        print("This demonstration already has a saved report. Run check to inspect and retry it.")
        return
    store = ReportStore(directory / "reports.sqlite3")
    state = new_round(randint=lambda low, high: 50)
    before = capture_game_state(state)
    outcome, message = submit_guess(state, "90")
    events = record_guess(
        [], before, state, outcome=outcome, displayed_hint=message,
        displayed_attempts_left=before["attempt_limit"] - before["attempts"],
        displayed_score=before["score"],
    )
    owner = store.create_player()
    report = store.submit_report(
        owner_id=owner["id"], submission_id=str(uuid4()),
        description="I guessed 90 with a secret of 50, but the hint said to go HIGHER.",
        expected_behavior="The hint should tell me to go LOWER.",
        snapshot=capture_snapshot(state, events),
    )
    receipt = {"owner_id": owner["id"], "report_id": report["id"]}
    with receipt_path.open("x", encoding="utf-8") as file:
        json.dump(receipt, file, indent=2)
    print(f"Saved report: {report['id']}")
    print(f"Status: {report['status']}")
    print(f"Database: {store.path}")
    print("This process can now end. Run check to reopen the database and retry the submission.")


def check(directory):
    receipt_path = directory / "receipt.json"
    if not receipt_path.exists():
        raise SystemExit("No demonstration receipt exists. Run save first.")
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    if not (directory / "reports.sqlite3").is_file():
        raise SystemExit("The demonstration database is missing; no new database was created.")
    store = ReportStore(directory / "reports.sqlite3")
    report = store.get_report(receipt["owner_id"], receipt["report_id"])
    if report is None:
        raise SystemExit("The demonstration report is missing; no replacement was created.")
    fields = {
        "owner_id": report["owner_id"], "submission_id": report["submission_id"],
        "description": report["description"], "expected_behavior": report["expected_behavior"],
        "snapshot": report["snapshot"],
    }
    retry = store.submit_report(**fields)
    conflict_rejected = False
    try:
        store.submit_report(**dict(fields, description="Different content for the same submission."))
    except SubmissionConflictError:
        conflict_rejected = True
    count = len(store.list_reports(report["owner_id"]))
    unchanged = store.get_report(report["owner_id"], report["id"]) == report
    print(json.dumps(report, indent=2))
    print("\nManual checkpoint summary")
    print(f"Loaded saved report: {report['id']}")
    print(f"Retry returned the same report and timestamp: {retry == report}")
    print(f"Reports for this player: {count}")
    print(f"Conflicting retry rejected: {conflict_rejected}")
    print(f"Original report unchanged: {unchanged}")
    if not (retry == report and count == 1 and conflict_rejected and unchanged):
        raise SystemExit("Storage checkpoint failed; inspect the results above.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("save", "check"))
    parser.add_argument(
        "--directory", type=Path,
        default=Path(__file__).resolve().parents[1] / ".local" / "storage-demo",
        help="Directory for this demonstration's database and receipt.",
    )
    args = parser.parse_args()
    if args.action == "save":
        save(args.directory)
    else:
        check(args.directory)


if __name__ == "__main__":
    main()
