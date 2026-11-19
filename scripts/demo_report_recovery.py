"""Run the step 05 manual check against a disposable local database."""

from contextlib import closing
from hashlib import sha256
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory

from game_state import new_round
from repair.diagnostics import capture_snapshot
from repair.reporting import InvalidRecoveryCodeError, ReportService
from repair.storage import ReportStore


def check_recovery(path: Path) -> dict[str, bool]:
    service = ReportService(ReportStore(path))
    alice_code = service.create_identity()
    bob_code = service.create_identity()
    snapshot = capture_snapshot(new_round(randint=lambda low, high: 50), [])
    alice_report = service.submit_report(
        alice_code, submission_id="first", description="The hint points the wrong way.",
        snapshot=snapshot,
    )
    bob_report = service.submit_report(
        bob_code, submission_id="first", description="The score increased after a wrong guess.",
        snapshot=snapshot,
    )

    reopened = ReportService(ReportStore(path))
    try:
        reopened.list_reports("invalid")
    except InvalidRecoveryCodeError:
        invalid_denied = True
    else:
        invalid_denied = False

    with closing(sqlite3.connect(path)) as db:
        stored_hashes = {row[0] for row in db.execute("SELECT recovery_code_hash FROM players")}
    codes = (alice_code, bob_code)
    expected_hashes = {sha256(code.encode("ascii")).digest() for code in codes}
    database_bytes = path.read_bytes()
    return {
        "First player recovered their report after reopening": reopened.list_reports(alice_code) == [alice_report],
        "Second player recovered their report after reopening": reopened.list_reports(bob_code) == [bob_report],
        "Second player's code cannot read the first player's report": reopened.get_report(bob_code, alice_report["id"]) is None,
        "Invalid code denied": invalid_denied,
        "Player summaries omit diagnostics": all("snapshot" not in report for report in (alice_report, bob_report)),
        "Stored hashes match both codes": stored_hashes == expected_hashes,
        "Plaintext codes absent from the database": all(code.encode("ascii") not in database_bytes for code in codes),
    }


def main():
    local = Path(__file__).resolve().parents[1] / ".local"
    local.mkdir(exist_ok=True)
    with TemporaryDirectory(prefix="recovery-demo-", dir=local) as directory:
        results = check_recovery(Path(directory) / "reports.sqlite3")
    for label, passed in results.items():
        print(f"{label}: {passed}")
    if not all(results.values()):
        raise SystemExit("Recovery checkpoint failed")


if __name__ == "__main__":
    main()
