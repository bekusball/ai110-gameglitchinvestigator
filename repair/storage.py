"""Internal persistence for players and reports."""

from contextlib import contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
from typing import Any
from uuid import uuid4

from repair.diagnostics import capture_snapshot
from repair.queue_log import queue_event


DATABASE_VERSION = 3
DEFAULT_DB_PATH = Path(__file__).resolve().parents[1] / ".local" / "reports.sqlite3"

REPORT_PROGRESS_JOIN = "LEFT JOIN repair_jobs AS j ON j.report_id = r.id"
REPORT_PROGRESS_COLUMNS = """
    CASE
        WHEN j.status IS NULL THEN 'not_queued'
        WHEN j.status IN ('claimed', 'dispatched') THEN 'investigating'
        ELSE j.status
    END AS investigation_status,
    j.reason AS investigation_reason
"""
LEGACY_PROGRESS_COLUMNS = "'not_queued' AS investigation_status, NULL AS investigation_reason"


class StorageError(RuntimeError):
    pass


class StorageBusyError(StorageError):
    pass


class SchemaVersionError(StorageError):
    pass


class SubmissionConflictError(ValueError):
    pass


class UnknownPlayerError(ValueError):
    pass


def _utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def _repair_attempt_limit() -> int:
    message = "GGI_MAX_REPAIR_ATTEMPTS must be an integer between 1 and 10"
    try:
        limit = int(os.environ.get("GGI_MAX_REPAIR_ATTEMPTS", "2"))
    except ValueError:
        raise StorageError(message) from None
    if not 1 <= limit <= 10:
        raise StorageError(message)
    return limit


def _text(value, field, limit, *, required=True):
    if not isinstance(value, str) or len(value) > limit:
        raise ValueError(f"Invalid report field: {field}")
    value = value.strip()
    if required and not value:
        raise ValueError(f"Missing report field: {field}")
    return value


def _snapshot_json(snapshot):
    if not isinstance(snapshot, dict):
        raise ValueError("Invalid diagnostic snapshot")
    if type(snapshot.get("schema_version")) is not int or snapshot["schema_version"] != 1:
        raise ValueError("Unsupported diagnostic snapshot version")
    try:
        validated = capture_snapshot(snapshot["game"], snapshot["events"], snapshot["source"])
    except KeyError:
        raise ValueError("Diagnostic snapshot is missing required fields") from None
    if validated != snapshot:
        # A frozen snapshot should already satisfy the allowlist and bounds.
        # Reject changes rather than silently rewriting the player's evidence.
        raise ValueError("Diagnostic snapshot does not match the version 1 format")
    return json.dumps(validated, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _report(row: sqlite3.Row | None) -> dict[str, Any]:
    if row is None:
        raise StorageError("Expected report row is missing; the operation did not complete")
    result = dict(row)
    try:
        result["snapshot"] = json.loads(result.pop("snapshot_json"))
    except (json.JSONDecodeError, TypeError):
        raise StorageError("Stored report data is unreadable") from None
    return result


class ReportStore:
    """Short-lived connections and atomic writes to one local database.

    Owner IDs scope queries. Player access goes through ReportService, which
    resolves ownership from a recovery code.
    """

    def __init__(self, path=None, *, timeout=2.0):
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 0 <= timeout <= 5:
            raise ValueError("Storage timeout must be between zero and five seconds")
        self.timeout = timeout
        try:
            self.path = Path(DEFAULT_DB_PATH if path is None else path).resolve()
            self.path.parent.mkdir(parents=True, exist_ok=True)
        except OSError:
            raise StorageError("Report storage location is unavailable") from None
        self._initialize()

    @contextmanager
    def _connection(self, *, read_only=False):
        db = None
        try:
            if read_only:
                db = sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True, timeout=self.timeout)
            else:
                db = sqlite3.connect(self.path, timeout=self.timeout)
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys = ON")
            # Commit only after successful completion; otherwise roll back.
            with db:
                yield db
        except sqlite3.Error as error:
            code = getattr(error, "sqlite_errorcode", 0) & 0xFF
            if code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                raise StorageBusyError("Report storage is busy; retry the operation") from None
            raise StorageError("Report storage is unavailable; the operation did not complete") from None
        finally:
            if db is not None:
                db.close()

    def _initialize(self):
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version == 0 and db.execute(
                "SELECT name FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' LIMIT 1"
            ).fetchone() is None:
                self._create_reports(db)
                version = 1
            if version not in (1, 2, DATABASE_VERSION):
                raise SchemaVersionError("Unsupported report database schema; existing data was not changed")
            if version == 1:
                self._add_recovery_codes(db)
            # Catch incomplete or unrelated tables before adding new tables.
            db.execute("SELECT id, created_at, recovery_code_hash FROM players LIMIT 0")
            db.execute("""SELECT id, owner_id, submission_id, created_at,
                          description, expected_behavior, snapshot_json, status
                          FROM reports LIMIT 0""")
            if version < DATABASE_VERSION:
                self._add_repair_queue(db)
                db.execute(f"PRAGMA user_version = {DATABASE_VERSION}")
            db.execute("""SELECT report_id, status, reason, max_attempts, available_at,
                                 lease_token, lease_until, attempt_number FROM repair_jobs LIMIT 0""")
            db.execute("""SELECT report_id, number, status, reason, pre_dispatch_retries,
                                 reserved_at, dispatched_at, finished_at FROM repair_attempts LIMIT 0""")

    @staticmethod
    def _create_reports(db):
        db.execute("""CREATE TABLE players (
            id TEXT PRIMARY KEY NOT NULL,
            created_at TEXT NOT NULL
        )""")
        db.execute("""CREATE TABLE reports (
            id TEXT PRIMARY KEY NOT NULL,
            owner_id TEXT NOT NULL REFERENCES players(id),
            submission_id TEXT NOT NULL,
            created_at TEXT NOT NULL,
            description TEXT NOT NULL CHECK(length(description) BETWEEN 1 AND 2000),
            expected_behavior TEXT NOT NULL CHECK(length(expected_behavior) <= 1000),
            snapshot_json TEXT NOT NULL,
            status TEXT NOT NULL CHECK(status = 'received'),
            UNIQUE(owner_id, submission_id)
        )""")
        db.execute("CREATE INDEX reports_by_owner_time ON reports(owner_id, created_at DESC, id DESC)")

    @staticmethod
    def _add_recovery_codes(db):
        # Existing internal demo identities get NULL and retain their reports.
        db.execute("""ALTER TABLE players ADD COLUMN recovery_code_hash BLOB
            CHECK(recovery_code_hash IS NULL OR
                (typeof(recovery_code_hash) = 'blob' AND length(recovery_code_hash) = 32))""")
        db.execute("CREATE UNIQUE INDEX players_by_recovery_hash ON players(recovery_code_hash)")

    @staticmethod
    def _add_repair_queue(db):
        db.execute("""CREATE TABLE repair_jobs (
            report_id TEXT PRIMARY KEY NOT NULL REFERENCES reports(id),
            status TEXT NOT NULL CHECK(status IN (
                'queued', 'claimed', 'dispatched', 'simulated_complete',
                'unsupported', 'failed', 'attempts_exhausted'
            )),
            reason TEXT,
            max_attempts INTEGER NOT NULL CHECK(max_attempts BETWEEN 1 AND 10),
            attempt_number INTEGER NOT NULL DEFAULT 0 CHECK(attempt_number BETWEEN 0 AND max_attempts),
            available_at REAL NOT NULL,
            lease_token TEXT,
            lease_until REAL,
            CHECK(
                (status IN ('claimed', 'dispatched') AND lease_token IS NOT NULL AND lease_until IS NOT NULL)
                OR (status NOT IN ('claimed', 'dispatched') AND lease_token IS NULL AND lease_until IS NULL)
            )
        )""")
        db.execute("CREATE INDEX repair_jobs_ready ON repair_jobs(status, available_at, report_id)")
        db.execute("CREATE INDEX repair_jobs_leases ON repair_jobs(status, lease_until)")
        db.execute("""CREATE TABLE repair_attempts (
            report_id TEXT NOT NULL REFERENCES repair_jobs(report_id),
            number INTEGER NOT NULL CHECK(number > 0),
            status TEXT NOT NULL CHECK(status IN ('reserved', 'dispatched', 'succeeded', 'unsupported', 'failed')),
            reason TEXT,
            pre_dispatch_retries INTEGER NOT NULL DEFAULT 0 CHECK(pre_dispatch_retries BETWEEN 0 AND 2),
            reserved_at REAL NOT NULL,
            dispatched_at REAL,
            finished_at REAL,
            PRIMARY KEY (report_id, number)
        )""")

    def create_player(self, *, recovery_code_hash: bytes | None = None) -> dict[str, str]:
        if recovery_code_hash is not None and (
            not isinstance(recovery_code_hash, bytes) or len(recovery_code_hash) != 32
        ):
            raise ValueError("Invalid recovery code hash")
        player = {"id": str(uuid4()), "created_at": _utc_now()}
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("INSERT INTO players(id, created_at, recovery_code_hash) VALUES (?, ?, ?)",
                       (player["id"], player["created_at"], recovery_code_hash))
        return player

    def find_player_by_recovery_hash(self, recovery_code_hash: bytes) -> str | None:
        with self._connection() as db:
            row = db.execute("SELECT id FROM players WHERE recovery_code_hash = ?",
                             (recovery_code_hash,)).fetchone()
        return row["id"] if row is not None else None

    def get_player(self, player_id):
        player_id = _text(player_id, "player_id", 128)
        with self._connection() as db:
            row = db.execute("SELECT id, created_at FROM players WHERE id = ?", (player_id,)).fetchone()
        return dict(row) if row is not None else None

    def submit_report(self, *, owner_id, submission_id, description, snapshot,
                      expected_behavior="") -> dict[str, Any]:
        owner_id = _text(owner_id, "owner_id", 128)
        submission_id = _text(submission_id, "submission_id", 128)
        description = _text(description, "description", 2000)
        expected_behavior = _text(expected_behavior, "expected_behavior", 1000, required=False)
        encoded = _snapshot_json(snapshot)
        with self._connection() as db:
            # Serialize the lookup and insert across independent connections.
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT id FROM players WHERE id = ?", (owner_id,)).fetchone() is None:
                raise UnknownPlayerError("Report owner does not exist")
            existing = db.execute(
                f"""SELECT r.*, {REPORT_PROGRESS_COLUMNS} FROM reports AS r
                    {REPORT_PROGRESS_JOIN} WHERE r.owner_id = ? AND r.submission_id = ?""",
                (owner_id, submission_id),
            ).fetchone()
            if existing is not None:
                if (existing["description"], existing["expected_behavior"], existing["snapshot_json"]) != (
                    description, expected_behavior, encoded,
                ):
                    raise SubmissionConflictError("This submission ID was already used with different content")
                return _report(existing)
            report_id, created_at = str(uuid4()), _utc_now()
            db.execute("""INSERT INTO reports
                (id, owner_id, submission_id, created_at, description,
                 expected_behavior, snapshot_json, status)
                VALUES (?, ?, ?, ?, ?, ?, ?, 'received')""",
                (report_id, owner_id, submission_id, created_at, description, expected_behavior, encoded),
            )
            report = _report(db.execute("SELECT * FROM reports WHERE id = ?", (report_id,)).fetchone())
            max_attempts = _repair_attempt_limit()
            available_at = datetime.fromisoformat(created_at).timestamp()
            db.execute("""INSERT INTO repair_jobs (report_id, status, max_attempts, available_at)
                          VALUES (?, 'queued', ?, ?)""",
                       (report_id, max_attempts, available_at))
        queue_event("queue.enqueued", report_id=report_id, status="queued",
                    max_attempts=max_attempts, available_at=available_at)
        return {**report, "investigation_status": "queued", "investigation_reason": None}

    def get_report(self, owner_id, report_id) -> dict[str, Any] | None:
        owner_id = _text(owner_id, "owner_id", 128)
        report_id = _text(report_id, "report_id", 128)
        with self._connection() as db:
            row = db.execute(
                f"""SELECT r.*, {REPORT_PROGRESS_COLUMNS} FROM reports AS r
                    {REPORT_PROGRESS_JOIN} WHERE r.owner_id = ? AND r.id = ?""",
                (owner_id, report_id),
            ).fetchone()
            return _report(row) if row is not None else None

    def list_reports(self, owner_id):
        """Return newest-first summaries; detailed diagnostics are loaded on demand."""
        owner_id = _text(owner_id, "owner_id", 128)
        with self._connection() as db:
            rows = db.execute(f"""SELECT r.id, r.owner_id, r.submission_id, r.created_at,
                                  r.description, r.expected_behavior, r.status, {REPORT_PROGRESS_COLUMNS}
                                  FROM reports AS r {REPORT_PROGRESS_JOIN} WHERE r.owner_id = ?
                                  ORDER BY r.created_at DESC, r.id DESC""", (owner_id,)).fetchall()
        return [dict(row) for row in rows]
