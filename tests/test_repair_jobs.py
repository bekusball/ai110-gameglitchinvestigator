from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from hashlib import sha256
import json
import logging
from pathlib import Path
import sqlite3
import subprocess
import sys
from time import time

import pytest

from game_state import new_round, submit_guess
from repair import developer, storage
from repair.developer import DeveloperReportService, initialize_developer_key
from repair.diagnostics import capture_game_state, capture_snapshot, record_guess
from repair.jobs import RepairQueue
from repair.reporting import ReportService
from repair.worker import process_one
from scripts import developer_inbox, report_history


REVERSED_HIGH_HINT = "📈 Go HIGHER!"
REVERSED_LOW_HINT = "📉 Go LOWER!"


def snapshot(guess=None, *, hint=None):
    state = new_round(randint=lambda low, high: 50)
    events = []
    if guess is not None:
        before = capture_game_state(state)
        outcome, _ = submit_guess(state, str(guess))
        events = record_guess(
            [], before, state, outcome=outcome, displayed_hint=hint,
            displayed_attempts_left=7, displayed_score=0,
        )
    return capture_snapshot(state, events, {"revision": "a" * 40, "digest": "b" * 64})


@pytest.fixture
def reports(tmp_path):
    store = storage.ReportStore(tmp_path / "reports.sqlite3")
    service = ReportService(store)
    code = service.create_identity()
    return store, service, code


def submit(reports, submission_id="first", packet=None, description="Hint reversed"):
    _, service, code = reports
    return service.submit_report(
        code, submission_id=submission_id, description=description,
        snapshot=snapshot(90, hint=REVERSED_HIGH_HINT) if packet is None else packet,
    )


def rows(path, query, params=()):
    with closing(sqlite3.connect(path)) as db:
        return db.execute(query, params).fetchall()


def execute(path, sql):
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(sql)


def v2_reports(path):
    """Create an actual v2 database independently of the v3 migration."""
    code = "ggi_" + "1" * 64
    created = "2026-11-19T00:00:00+00:00"
    packet = snapshot()
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript("""
            CREATE TABLE players (id TEXT PRIMARY KEY, created_at TEXT NOT NULL,
                                  recovery_code_hash BLOB);
            CREATE UNIQUE INDEX players_by_recovery_hash ON players(recovery_code_hash);
            CREATE TABLE reports (
                id TEXT PRIMARY KEY, owner_id TEXT NOT NULL REFERENCES players(id),
                submission_id TEXT NOT NULL, created_at TEXT NOT NULL,
                description TEXT NOT NULL, expected_behavior TEXT NOT NULL,
                snapshot_json TEXT NOT NULL, status TEXT NOT NULL CHECK(status = 'received'),
                UNIQUE(owner_id, submission_id)
            );
            CREATE INDEX reports_by_owner_time ON reports(owner_id, created_at DESC, id DESC);
            PRAGMA user_version = 2;
        """)
        db.execute("INSERT INTO players VALUES (?, ?, ?)",
                   ("owner", created, sha256(code.encode("ascii")).digest()))
        db.execute("INSERT INTO reports VALUES (?, ?, ?, ?, ?, ?, ?, 'received')",
                   ("existing", "owner", "first", created, "Hint reversed", "",
                    json.dumps(packet, ensure_ascii=False, sort_keys=True, separators=(",", ":"))))
    return code, packet


def test_new_report_queues_one_job_and_retries_reuse_it(reports, caplog):
    caplog.set_level(logging.INFO, logger="repair.queue")
    first = submit(reports)
    assert first["status"] == "received"
    assert first.get("investigation_status") == "queued"
    assert first.get("investigation_reason") is None
    assert submit(reports) == first
    assert rows(reports[0].path, "SELECT report_id, max_attempts FROM repair_jobs") == [(first["id"], 2)]
    with pytest.raises(storage.SubmissionConflictError):
        submit(reports, description="Different report")
    [message] = [record.message for record in caplog.records if record.message.startswith("queue.enqueued ")]
    payload = json.loads(message.split(" ", 1)[1])
    assert payload["report_id"] == first["id"]
    assert payload["status"] == "queued"
    assert payload["max_attempts"] == 2
    assert "Hint reversed" not in message


def test_report_save_rolls_back_if_job_insert_fails(reports, caplog):
    caplog.set_level(logging.INFO, logger="repair.queue")
    store, service, code = reports
    assert "repair_jobs" in dict(rows(store.path, "SELECT name, type FROM sqlite_master"))
    execute(store.path, """CREATE TRIGGER reject_job BEFORE INSERT ON repair_jobs
                           BEGIN SELECT RAISE(ABORT, 'private job insert error'); END""")
    with pytest.raises(storage.StorageError, match="unavailable"):
        submit(reports)
    assert service.list_reports(code) == []
    assert rows(store.path, "SELECT report_id FROM repair_jobs") == []
    assert "queue.enqueued" not in caplog.text


def test_v2_inbox_reads_without_migrating_then_upgrade_preserves_legacy_report(tmp_path):
    path = tmp_path / "reports.sqlite3"
    code, packet = v2_reports(path)
    credential = tmp_path / "developer-key.json"
    key = initialize_developer_key(credential)
    inbox = DeveloperReportService(path, credential_path=credential)
    before = path.read_bytes()
    old = inbox.get_report(key, "existing")
    assert old is not None and old.get("investigation_status") == "not_queued"
    assert path.read_bytes() == before

    store = storage.ReportStore(path)
    service = ReportService(store)
    assert rows(path, "PRAGMA user_version") == [(storage.DATABASE_VERSION,)]
    assert inbox.get_report(key, "existing") == old
    assert old["snapshot"] == packet
    retry = submit((store, service, code), packet=packet)
    assert (retry["id"], retry["investigation_status"]) == ("existing", "not_queued")
    assert rows(path, "SELECT report_id FROM repair_jobs") == []
    fresh = submit((store, service, code), submission_id="new")
    assert rows(path, "SELECT report_id FROM repair_jobs") == [(fresh["id"],)]


def test_v2_migration_rolls_back_partial_schema(tmp_path):
    path = tmp_path / "reports.sqlite3"
    v2_reports(path)
    execute(path, "CREATE TABLE repair_attempts (legacy TEXT)")
    before = path.read_bytes()
    with pytest.raises(storage.StorageError):
        storage.ReportStore(path)
    assert path.read_bytes() == before


def test_job_keeps_its_configured_attempt_budget(reports, monkeypatch):
    monkeypatch.setenv("GGI_MAX_REPAIR_ATTEMPTS", "1")
    first = submit(reports)
    monkeypatch.setenv("GGI_MAX_REPAIR_ATTEMPTS", "3")
    assert submit(reports) == first
    second = submit(reports, "second")
    assert dict(rows(reports[0].path, "SELECT report_id, max_attempts FROM repair_jobs")) == {
        first["id"]: 1, second["id"]: 3,
    }


def test_invalid_attempt_limit_leaves_no_partial_report(reports, monkeypatch):
    store, service, code = reports
    monkeypatch.setenv("GGI_MAX_REPAIR_ATTEMPTS", "0")
    with pytest.raises(storage.StorageError, match="GGI_MAX_REPAIR_ATTEMPTS"):
        submit(reports)
    assert service.list_reports(code) == []
    assert rows(store.path, "SELECT report_id FROM repair_jobs") == []


class Clock:
    def __init__(self):
        self.now = time() + 10

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


def progress(reports, report):
    _, service, code = reports
    result = service.get_report(code, report["id"])
    assert result is not None, f"Expected report {report['id']} in the player's history"
    return result["investigation_status"], result["investigation_reason"]


def attempts(reports):
    return rows(reports[0].path, """
        SELECT number, status, pre_dispatch_retries, dispatched_at IS NOT NULL, reason
        FROM repair_attempts ORDER BY number
    """)


def test_concurrent_workers_claim_each_job_once_in_fifo_order(reports):
    first = submit(reports)
    clock = Clock()
    store = reports[0]
    queues = [RepairQueue(storage.ReportStore(store.path), clock=clock) for _ in range(2)]
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(queue.claim_next) for queue in queues]
        active = [claim for future in futures if (claim := future.result(timeout=5)) is not None]
    assert [(claim.report_id, claim.attempt_number) for claim in active] == [(first["id"], 1)]
    assert progress(reports, first) == ("investigating", None)
    second = submit(reports, "second")
    third = submit(reports, "third")
    second_claim = queues[0].claim_next()
    assert second_claim is not None
    assert second_claim.report_id == second["id"]
    third_claim = queues[1].claim_next()
    assert third_claim is not None
    assert third_claim.report_id == third["id"]
    assert queues[0].claim_next() is None


def test_idle_poll_does_not_take_a_write_lock(reports):
    stored = reports[0]
    queue = RepairQueue(stored)
    with closing(sqlite3.connect(stored.path)) as blocker, blocker:
        blocker.execute("BEGIN IMMEDIATE")
        assert queue.claim_next() is None


def test_expired_pre_dispatch_claim_reuses_reservation_after_restart(reports):
    report = submit(reports)
    clock = Clock()
    queue = RepairQueue(reports[0], clock=clock)
    old = queue.claim_next()
    assert old is not None
    clock.advance(30)
    reopened = RepairQueue(storage.ReportStore(reports[0].path), clock=clock)
    assert not queue.dispatch(old), "A claim loses authority as soon as it expires"
    assert reopened.claim_next() is None
    assert progress(reports, report) == ("queued", None)
    assert attempts(reports) == [(1, "reserved", 1, 0, "setup_expired")]
    clock.advance(2)
    replacement = reopened.claim_next()
    assert replacement is not None and replacement.attempt_number == old.attempt_number
    assert not queue.dispatch(old)
    assert not queue.finish(old, "unsupported")
    assert reopened.dispatch(replacement)
    assert not reopened.dispatch(replacement), "Duplicate dispatch must be refused"
    assert reopened.finish(replacement, "simulated_complete")
    assert not reopened.finish(replacement, "simulated_complete")
    assert progress(reports, report) == ("simulated_complete", "simulation_only")


def test_expired_dispatched_claim_consumes_attempt_and_rejects_late_result(reports):
    report = submit(reports)
    clock = Clock()
    queue = RepairQueue(reports[0], clock=clock)
    old = queue.claim_next()
    assert old is not None and queue.dispatch(old)
    clock.advance(30)
    reopened = RepairQueue(storage.ReportStore(reports[0].path), clock=clock)
    assert not queue.finish(old, "simulated_complete")
    assert reopened.claim_next() is None
    assert attempts(reports) == [(1, "failed", 0, 1, "outcome_unknown")]
    clock.advance(2)
    replacement = reopened.claim_next()
    assert replacement is not None and replacement.attempt_number == 2
    assert not queue.finish(old, "simulated_complete")
    assert reopened.dispatch(replacement)
    clock.advance(30)
    assert reopened.claim_next() is None
    assert progress(reports, report) == ("attempts_exhausted", "outcome_unknown")
    assert [row[2:4] for row in attempts(reports)] == [(0, 1), (0, 1)]


class SetupFailure:
    def supports(self, snapshot):
        raise RuntimeError("PRIVATE backend failure")

    def simulate(self, snapshot):
        pytest.fail("Setup failure must never dispatch generation")


def test_pre_dispatch_infrastructure_retries_are_bounded_and_persisted(reports):
    report = submit(reports)
    clock = Clock()
    for retry in range(3):
        queue = RepairQueue(storage.ReportStore(reports[0].path), clock=clock)
        assert process_one(queue, SetupFailure())
        assert not process_one(queue, SetupFailure())
        if retry < 2:
            assert progress(reports, report) == ("queued", None)
            assert attempts(reports) == [(1, "reserved", retry + 1, 0, "setup_failed")]
        clock.advance(2)
    assert progress(reports, report) == ("failed", "setup_failed")
    assert attempts(reports) == [(1, "failed", 2, 0, "setup_failed")]
    assert not process_one(queue, SetupFailure())


@pytest.mark.parametrize("reason", ["generation_error", "failed_checks"])
def test_dispatched_failures_use_distinct_attempts_until_exhausted(reports, reason):
    class FailingAdapter:
        def supports(self, snapshot):
            return True

        def simulate(self, snapshot):
            if reason == "generation_error":
                raise RuntimeError("PRIVATE provider failure")
            return False

    report = submit(reports)
    clock = Clock()
    queue = RepairQueue(reports[0], clock=clock)
    assert process_one(queue, FailingAdapter())
    assert progress(reports, report) == ("queued", None)
    assert not process_one(queue, FailingAdapter())
    clock.advance(2)
    assert process_one(queue, FailingAdapter())
    assert progress(reports, report) == ("attempts_exhausted", reason)
    assert attempts(reports) == [(1, "failed", 0, 1, reason), (2, "failed", 0, 1, reason)]
    assert submit(reports)["investigation_status"] == "attempts_exhausted"


def test_adapter_runs_after_dispatch_commit_and_outside_write_lock(reports):
    store = reports[0]

    class ObservingAdapter:
        def supports(self, snapshot):
            return True

        def simulate(self, snapshot):
            with closing(sqlite3.connect(store.path, timeout=0)) as db, db:
                db.execute("BEGIN IMMEDIATE")
                assert db.execute("SELECT status FROM repair_attempts").fetchone() == ("dispatched",)
            return True

    report = submit(reports)
    assert process_one(RepairQueue(store), ObservingAdapter())
    assert progress(reports, report) == ("simulated_complete", "simulation_only")


@pytest.mark.parametrize(("guess", "hint", "status", "reason", "dispatched"), [
    (90, REVERSED_HIGH_HINT, "simulated_complete", "simulation_only", 1),
    (40, REVERSED_LOW_HINT, "simulated_complete", "simulation_only", 1),
    (None, None, "unsupported", "no_matching_hint", 0),
    (90, "Go LOWER!", "unsupported", "no_matching_hint", 0),
    (90, "Unrecognized text says HIGHER", "unsupported", "no_matching_hint", 0),
])
def test_default_adapter_uses_frozen_hint_evidence(reports, guess, hint, status, reason, dispatched):
    report = submit(reports, packet=snapshot(guess, hint=hint))
    assert process_one(RepairQueue(reports[0]))
    assert progress(reports, report) == (status, reason)
    [attempt] = attempts(reports)
    assert attempt[3] == dispatched


def test_worker_command_processes_at_most_one_job_per_invocation(reports):
    first = submit(reports, description="PRIVATE first")
    second = submit(reports, "second", packet=snapshot())
    command = [sys.executable, "-m", "scripts.repair_worker", "--once",
               "--database", str(reports[0].path)]

    def run_worker(*options):
        result = subprocess.run([*command, *options], cwd=Path(__file__).resolve().parents[1],
                                capture_output=True, text=True, timeout=10, check=True)
        assert "PRIVATE" not in result.stdout + result.stderr
        events = {}
        for line in result.stderr.splitlines():
            _, _, message = line.partition(" INFO ")
            if message:
                event, payload = message.split(" ", 1)
                events[event] = json.loads(payload)
        return events

    events = run_worker()
    assert list(events) == ["queue.claimed", "worker.received", "queue.dispatched", "queue.outcome"]
    assert all(payload["report_id"] == first["id"] and payload["attempt"] == 1
               for payload in events.values())
    assert "snapshot" not in events["worker.received"]
    assert events["queue.outcome"]["outcome"] == "simulated_complete"
    assert events["queue.outcome"]["status"] == "simulated_complete"
    assert progress(reports, first) == ("simulated_complete", "simulation_only")
    assert progress(reports, second) == ("queued", None)
    events = run_worker("--show-payloads")
    assert list(events) == ["queue.claimed", "worker.received", "queue.outcome"]
    assert events["worker.received"]["snapshot"] == snapshot()
    assert events["queue.outcome"]["status"] == "unsupported"
    assert progress(reports, second) == ("unsupported", "no_matching_hint")
    assert run_worker() == {}


def test_live_worker_keeps_pre_notice_report_local(reports):
    store, service, code = reports
    report = submit(reports)
    assert process_one(RepairQueue(store), provider_factory=lambda: pytest.fail("provider must not be called"))
    assert service.get_report(code, report["id"])["investigation_reason"] == "no_ai_notice"


def test_both_report_clis_show_current_progress(reports, tmp_path, monkeypatch, capsys):
    store, _, player_code = reports
    report = submit(reports)
    assert process_one(RepairQueue(store))
    credential = tmp_path / "developer-key.json"
    key = initialize_developer_key(credential)
    monkeypatch.setattr(storage, "DEFAULT_DB_PATH", store.path)
    monkeypatch.setattr(developer, "DEFAULT_CREDENTIAL_PATH", credential)
    monkeypatch.setattr(report_history, "getpass", lambda prompt: player_code)
    monkeypatch.setattr(developer_inbox, "getpass", lambda prompt: key)

    assert report_history.main(["--report-id", report["id"]]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result == {**report, "investigation_status": "simulated_complete",
                      "investigation_reason": "simulation_only"}
    assert developer_inbox.main(["show", report["id"]]) == 0
    detail = json.loads(capsys.readouterr().out)
    assert detail == {**result, "snapshot": snapshot(90, hint=REVERSED_HIGH_HINT)}
