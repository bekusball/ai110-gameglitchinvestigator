from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import datetime, timezone
import sqlite3
from threading import Barrier
from uuid import UUID

import pytest

from repair.storage import (
    DATABASE_VERSION, ReportStore, SchemaVersionError, StorageBusyError, StorageError,
    SubmissionConflictError, UnknownPlayerError,
)


def snapshot():
    return {
        "schema_version": 1,
        "game": {
            "difficulty": "Normal", "secret": 50, "attempts": 1,
            "attempt_limit": 8, "score": 0, "status": "playing", "history": [],
        },
        "events": [],
        "source": {"revision": "a" * 40, "digest": "b" * 64},
    }


def setup_store(tmp_path, **options):
    path = tmp_path / "reports.sqlite3"
    store = ReportStore(path, **options)
    player = store.create_player()
    return path, store, player["id"]


def submit(store, owner_id, **changes):
    fields = {
        "owner_id": owner_id, "submission_id": "submission-one",
        "description": "The hint points the wrong way.",
        "expected_behavior": "The hint should point toward the secret.",
        "snapshot": snapshot(),
    }
    fields.update(changes)
    return store.submit_report(**fields)


def test_player_and_report_survive_reopening_database(tmp_path):
    path, store, owner_id = setup_store(tmp_path)
    before = datetime.now(timezone.utc)
    report = submit(store, owner_id)
    assert str(UUID(report["id"])) == report["id"]
    assert before <= datetime.fromisoformat(report["created_at"]) <= datetime.now(timezone.utc)
    assert report["status"] == "received"
    assert report["snapshot"] == snapshot()
    reopened = ReportStore(path)
    player = reopened.get_player(owner_id)
    assert player is not None, "Player record did not survive reopening the database"
    assert player["id"] == owner_id
    assert reopened.get_report(owner_id, report["id"]) == report
    with sqlite3.connect(path) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == DATABASE_VERSION


def test_identical_retry_returns_original_id_and_timestamp(tmp_path):
    path, store, owner_id = setup_store(tmp_path)
    first = submit(store, owner_id)
    retry = submit(ReportStore(path), owner_id)
    assert retry == first
    assert len(store.list_reports(owner_id)) == 1


@pytest.mark.parametrize("changed", ["description", "expected_behavior", "snapshot"])
def test_conflicting_retry_does_not_replace_report(tmp_path, changed):
    _, store, owner_id = setup_store(tmp_path)
    first = submit(store, owner_id)
    value = "Different content"
    if changed == "snapshot":
        value = snapshot()
        value["game"]["score"] = 5
    with pytest.raises(SubmissionConflictError):
        submit(store, owner_id, **{changed: value})
    assert store.get_report(owner_id, first["id"]) == first
    assert len(store.list_reports(owner_id)) == 1


def test_snapshot_object_key_order_does_not_make_a_conflicting_retry(tmp_path):
    _, store, owner_id = setup_store(tmp_path)
    first = submit(store, owner_id)
    reordered = dict(reversed(list(snapshot().items())))
    assert submit(store, owner_id, snapshot=reordered) == first


def test_different_submission_ids_create_distinct_reports(tmp_path):
    _, store, owner_id = setup_store(tmp_path)
    first = submit(store, owner_id)
    second = submit(store, owner_id, submission_id="submission-two")
    assert first["id"] != second["id"]
    summaries = store.list_reports(owner_id)
    assert {row["id"] for row in summaries} == {first["id"], second["id"]}
    assert all("snapshot" not in row for row in summaries)


def test_queries_are_scoped_to_owner_and_submission_ids_are_per_owner(tmp_path):
    _, store, owner_id = setup_store(tmp_path)
    other_id = store.create_player()["id"]
    first = submit(store, owner_id)
    second = submit(store, other_id)
    assert first["id"] != second["id"]
    assert store.get_report(other_id, first["id"]) is None
    assert store.get_report(other_id, "missing") is None
    assert [row["id"] for row in store.list_reports(other_id)] == [second["id"]]


def test_unknown_owner_cannot_create_report(tmp_path):
    path, store, _ = setup_store(tmp_path)
    with pytest.raises(UnknownPlayerError):
        submit(store, "missing")
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT COUNT(*) FROM reports").fetchone()[0] == 0


@pytest.mark.parametrize("changes", [
    {"description": "   "}, {"description": "x" * 2001},
    {"description": None}, {"expected_behavior": "x" * 1001},
    {"expected_behavior": None}, {"submission_id": ""},
    {"submission_id": "x" * 129}, {"submission_id": None},
])
def test_invalid_report_fields_leave_no_rows(tmp_path, changes):
    _, store, owner_id = setup_store(tmp_path)
    with pytest.raises(ValueError):
        submit(store, owner_id, **changes)
    assert store.list_reports(owner_id) == []


@pytest.mark.parametrize("kind", ["version", "boolean_version", "extra", "missing", "malformed"])
def test_unsupported_or_non_allowlisted_snapshot_is_not_saved(tmp_path, kind):
    _, store, owner_id = setup_store(tmp_path)
    payload = snapshot()
    if kind == "version":
        payload["schema_version"] = 2
    elif kind == "boolean_version":
        payload["schema_version"] = True
    elif kind == "extra":
        payload["game"]["password"] = "PRIVATE"
    elif kind == "missing":
        del payload["source"]
    else:
        payload["events"] = ["raw data"]
    with pytest.raises(ValueError):
        submit(store, owner_id, snapshot=payload)
    assert store.list_reports(owner_id) == []


def test_parameterized_text_and_whitespace_normalization(tmp_path):
    _, store, owner_id = setup_store(tmp_path)
    text = "It says 'higher'; DROP TABLE reports; -- 🎮"
    report = submit(store, owner_id, description=f"  {text}  ", expected_behavior="   ")
    assert report["description"] == text
    assert report["expected_behavior"] == ""
    assert submit(store, owner_id, description=text, expected_behavior="") == report


def test_saved_snapshot_is_detached_from_input_and_returned_values(tmp_path):
    _, store, owner_id = setup_store(tmp_path)
    payload = snapshot()
    saved = submit(store, owner_id, snapshot=payload)
    expected = deepcopy(saved)
    payload["game"]["score"] = 999
    saved["snapshot"]["game"]["score"] = 123
    assert store.get_report(owner_id, saved["id"]) == expected


def test_two_connections_submit_same_request_only_once(tmp_path):
    path, store, owner_id = setup_store(tmp_path)
    other = ReportStore(path)
    barrier = Barrier(2)

    def send(repository):
        barrier.wait(timeout=5)
        return submit(repository, owner_id)

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(send, store)
        second = pool.submit(send, other)
        assert first.result(timeout=10) == second.result(timeout=10)
    assert len(store.list_reports(owner_id)) == 1
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT COUNT(*) FROM repair_jobs").fetchone()[0] == 1


def test_database_enforces_submission_uniqueness(tmp_path):
    path, store, owner_id = setup_store(tmp_path)
    submit(store, owner_id)
    with sqlite3.connect(path) as db:
        with pytest.raises(sqlite3.IntegrityError):
            db.execute("""INSERT INTO reports
                SELECT 'different-id', owner_id, submission_id, created_at,
                       description, expected_behavior, snapshot_json, status, ai_notice_version
                FROM reports""")


def test_write_lock_is_retryable_and_does_not_create_partial_report(tmp_path):
    path, store, owner_id = setup_store(tmp_path, timeout=0.05)
    with sqlite3.connect(path) as blocker:
        blocker.execute("BEGIN IMMEDIATE")
        with pytest.raises(StorageBusyError, match="retry"):
            submit(store, owner_id)
        blocker.rollback()
    assert store.list_reports(owner_id) == []
    assert submit(store, owner_id)["status"] == "received"


def test_failed_write_rolls_back_and_does_not_expose_backend_error(tmp_path):
    path, store, owner_id = setup_store(tmp_path)
    with sqlite3.connect(path) as db:
        db.execute("""CREATE TRIGGER fail_report AFTER INSERT ON reports
                      BEGIN SELECT RAISE(ABORT, 'PRIVATE backend detail'); END""")
    with pytest.raises(StorageError) as error:
        submit(store, owner_id)
    assert "PRIVATE" not in str(error.value)
    assert store.list_reports(owner_id) == []
    with sqlite3.connect(path) as db:
        db.execute("DROP TRIGGER fail_report")
    assert submit(store, owner_id)["status"] == "received"


def test_submission_never_reports_success_with_a_missing_saved_row(tmp_path):
    path, store, owner_id = setup_store(tmp_path)
    first = submit(store, owner_id)
    with sqlite3.connect(path) as db:
        # Simulate an unexpected database side effect after an insert.
        db.execute("""CREATE TRIGGER discard_report AFTER INSERT ON reports
                      BEGIN
                          UPDATE reports SET description = 'Unexpected change' WHERE id != NEW.id;
                          DELETE FROM reports WHERE id = NEW.id;
                      END""")
    with pytest.raises(StorageError, match="missing"):
        submit(store, owner_id, submission_id="submission-two")
    # The failed write must roll back the side effect as well as the new report.
    assert store.get_report(owner_id, first["id"]) == first
    assert len(store.list_reports(owner_id)) == 1


@pytest.mark.parametrize("version", [0, DATABASE_VERSION + 1, 99])
def test_unrecognized_database_is_not_reset(tmp_path, version):
    path = tmp_path / "existing.sqlite3"
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE keep_me (value TEXT)")
        db.execute("INSERT INTO keep_me VALUES ('preserve this')")
        db.execute(f"PRAGMA user_version = {version}")
    before = path.read_bytes()
    with pytest.raises(SchemaVersionError):
        ReportStore(path)
    assert path.read_bytes() == before


def test_corrupt_database_is_not_reset(tmp_path):
    path = tmp_path / "corrupt.sqlite3"
    path.write_bytes(b"PRIVATE not a database")
    with pytest.raises(StorageError) as error:
        ReportStore(path)
    assert "PRIVATE" not in str(error.value)
    assert path.read_bytes() == b"PRIVATE not a database"


def test_unwritable_database_location_has_clear_error(tmp_path):
    directory = tmp_path / "directory-not-a-database"
    directory.mkdir()
    with pytest.raises(StorageError, match="storage"):
        ReportStore(directory)
