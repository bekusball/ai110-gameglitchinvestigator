from contextlib import closing
from hashlib import sha256
import secrets
import sqlite3

import pytest

from game_state import new_round
from repair.diagnostics import capture_snapshot
from repair.reporting import InvalidRecoveryCodeError, ReportService
from repair.storage import DATABASE_VERSION, ReportStore, StorageError, SubmissionConflictError


@pytest.fixture
def report_snapshot():
    return capture_snapshot(new_round(randint=lambda low, high: 50), [], {
        "revision": "a" * 40, "digest": "b" * 64,
    })


def submit(service, code, report_snapshot, **changes):
    fields = {
        "submission_id": "submission-1",
        "description": "The hint points the wrong way.",
        "snapshot": report_snapshot,
    }
    return service.submit_report(code, **(fields | changes))


def test_one_code_restores_entire_history_after_reopening_database(tmp_path, report_snapshot):
    path = tmp_path / "reports.sqlite3"
    service = ReportService(ReportStore(path))
    code = service.create_identity()
    first = submit(service, code, report_snapshot)
    second = submit(service, code, report_snapshot, submission_id="submission-2")

    reopened = ReportService(ReportStore(path))
    summaries = reopened.list_reports(f"  {code}\n")
    assert summaries == [second, first]
    assert reopened.get_report(code, first["id"]) == first
    assert set(first) == {
        "id", "created_at", "description", "expected_behavior", "status",
        "investigation_status", "investigation_reason",
    }
    assert first["status"] == "received"


def test_codes_use_32_random_bytes_and_only_hashes_are_persisted(
    tmp_path, monkeypatch, report_snapshot, capsys, caplog,
):
    path = tmp_path / "reports.sqlite3"
    draws = iter([b"\x00" * 32, b"\xff" * 32])
    sizes = []

    def token_bytes(size):
        sizes.append(size)
        return next(draws)

    monkeypatch.setattr(secrets, "token_bytes", token_bytes)
    service = ReportService(ReportStore(path))
    first, second = service.create_identity(), service.create_identity()
    assert sizes == [32, 32]
    assert first != second
    assert bytes.fromhex(first.removeprefix("ggi_")) == b"\x00" * 32
    assert bytes.fromhex(second.removeprefix("ggi_")) == b"\xff" * 32
    submit(service, first, report_snapshot)

    with closing(sqlite3.connect(path)) as db:
        stored = {row[0] for row in db.execute("SELECT recovery_code_hash FROM players")}
        evidence = db.execute("SELECT snapshot_json FROM reports").fetchone()[0]
    assert stored == {sha256(code.encode("ascii")).digest() for code in (first, second)}
    output = capsys.readouterr()
    for code in (first, second):
        assert code.encode("ascii") not in path.read_bytes()
        assert code not in evidence
        assert code not in output.out + output.err + caplog.text


@pytest.mark.parametrize("code", [None, "", "bad", "ggi_" + "1" * 64])
def test_missing_malformed_and_unknown_codes_are_denied_for_every_operation(
    tmp_path, code, report_snapshot,
):
    service = ReportService(ReportStore(tmp_path / "reports.sqlite3"))
    for operation in (
        lambda: service.list_reports(code),
        lambda: service.get_report(code, "missing"),
        lambda: submit(service, code, report_snapshot),
    ):
        with pytest.raises(InvalidRecoveryCodeError, match="Recovery code is invalid"):
            operation()


def test_cross_player_lookup_is_indistinguishable_from_a_missing_report(tmp_path, report_snapshot):
    service = ReportService(ReportStore(tmp_path / "reports.sqlite3"))
    first_code, second_code = service.create_identity(), service.create_identity()
    first = submit(service, first_code, report_snapshot)
    assert service.list_reports(second_code) == []
    assert service.get_report(second_code, first["id"]) is None
    assert service.get_report(second_code, "missing") is None
    second = submit(service, second_code, report_snapshot)
    assert second["id"] != first["id"]
    assert service.list_reports(first_code) == [first]
    assert service.list_reports(second_code) == [second]


def test_raw_player_id_cannot_authorize_report_access(tmp_path, report_snapshot):
    store = ReportStore(tmp_path / "reports.sqlite3")
    service = ReportService(store)
    player = store.create_player()
    store.submit_report(owner_id=player["id"], submission_id="internal",
                        description="Internal report", snapshot=report_snapshot)
    with pytest.raises(InvalidRecoveryCodeError):
        service.list_reports(player["id"])


def test_identical_and_conflicting_retries_use_authenticated_owner(tmp_path, report_snapshot):
    service = ReportService(ReportStore(tmp_path / "reports.sqlite3"))
    code = service.create_identity()
    first = submit(service, code, report_snapshot)
    assert submit(service, code, report_snapshot) == first
    with pytest.raises(SubmissionConflictError):
        submit(service, code, report_snapshot, description="Different content")
    assert service.list_reports(code) == [first]


@pytest.mark.parametrize("field", ["description", "expected_behavior", "submission_id"])
def test_report_fields_cannot_accidentally_store_a_recovery_code(tmp_path, report_snapshot, field):
    service = ReportService(ReportStore(tmp_path / "reports.sqlite3"))
    code = service.create_identity()
    with pytest.raises(ValueError, match="Remove the recovery code") as error:
        submit(service, code, report_snapshot, **{field: f"I pasted {code}"})
    assert code not in str(error.value)
    assert service.list_reports(code) == []


def test_game_hint_cannot_persist_a_recovery_code(tmp_path, report_snapshot):
    service = ReportService(ReportStore(tmp_path / "reports.sqlite3"))
    code = service.create_identity()
    counts = {"attempts": 1, "score": 0, "status": "playing"}
    report_snapshot["events"] = [{
        "kind": "guess_submitted", "guess": 90, "outcome": "Too High",
        "rejection": None, "displayed_hint": code, "before": counts, "after": counts,
        "displayed": {"attempts_left": 7, "score": 0},
    }]
    with pytest.raises(ValueError, match="Remove the recovery code"):
        submit(service, code, report_snapshot)
    assert service.list_reports(code) == []


def test_storage_upgrades_v1_in_place_and_preserves_legacy_reports(tmp_path):
    path = tmp_path / "reports.sqlite3"
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript("""
            CREATE TABLE players(id TEXT PRIMARY KEY NOT NULL, created_at TEXT NOT NULL);
            CREATE TABLE reports (
                id TEXT PRIMARY KEY NOT NULL,
                owner_id TEXT NOT NULL REFERENCES players(id),
                submission_id TEXT NOT NULL,
                created_at TEXT NOT NULL,
                description TEXT NOT NULL CHECK(length(description) BETWEEN 1 AND 2000),
                expected_behavior TEXT NOT NULL CHECK(length(expected_behavior) <= 1000),
                snapshot_json TEXT NOT NULL,
                status TEXT NOT NULL CHECK(status = 'received'),
                UNIQUE(owner_id, submission_id)
            );
            CREATE INDEX reports_by_owner_time ON reports(owner_id, created_at DESC, id DESC);
            INSERT INTO players VALUES ('legacy-player', '2026-11-19T00:00:00+00:00');
            INSERT INTO reports VALUES ('legacy-report', 'legacy-player', 'original',
                '2026-11-19T00:00:00+00:00', 'Original report', '', '{}', 'received');
            PRAGMA user_version = 1;
        """)

    store = ReportStore(path)
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (DATABASE_VERSION,)
        assert db.execute("SELECT COUNT(*) FROM repair_jobs").fetchone() == (0,)
        assert db.execute("SELECT recovery_code_hash FROM players").fetchone() == (None,)
    code = ReportService(store).create_identity()
    assert ReportService(ReportStore(path)).list_reports(code) == []
    legacy = store.get_report("legacy-player", "legacy-report")
    assert legacy is not None
    assert legacy["description"] == "Original report"


def test_migration_failure_rolls_back_schema_changes(tmp_path):
    path = tmp_path / "reports.sqlite3"
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript("""
            CREATE TABLE players(id TEXT PRIMARY KEY NOT NULL, created_at TEXT NOT NULL);
            CREATE TABLE reports(id TEXT PRIMARY KEY);
            PRAGMA user_version = 1;
        """)
    with pytest.raises(StorageError):
        ReportStore(path)
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (1,)
        assert [column[1] for column in db.execute("PRAGMA table_info(players)")] == ["id", "created_at"]
