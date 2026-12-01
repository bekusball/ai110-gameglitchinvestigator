"""Durable investigation claims and attempt history."""

from dataclasses import dataclass, field
import re
import sqlite3
from time import time
from typing import Literal
from uuid import uuid4

from repair.queue_log import queue_event
from repair.storage import ReportStore, StorageError


_LEASE_SECONDS = 30
_RETRY_SECONDS = 2
_MAX_SETUP_RETRIES = 2
_ACTIVE_ATTEMPT = """
    FROM repair_jobs AS j JOIN repair_attempts AS a
      ON a.report_id = j.report_id AND a.number = j.attempt_number
"""

WorkerOutcome = Literal[
    "unsupported", "setup_failed", "simulated_complete", "generation_error", "failed_checks",
    "validated", "provider_declined", "source_mismatch", "no_ai_notice", "private_credentials",
]


@dataclass(frozen=True)
class Claim:
    report_id: str
    attempt_number: int
    token: str = field(repr=False)
    snapshot_json: str = field(repr=False)
    description: str = field(default="", repr=False)
    expected_behavior: str = field(default="", repr=False)
    ai_notice_version: int = 0


class RepairQueue:
    """Use short SQLite transactions for ownership changes and attempt accounting."""

    def __init__(self, store: ReportStore, *, clock=time):
        self._store = store
        self._clock = clock

    def claim_next(self) -> Claim | None:
        now = self._clock()
        with self._store._connection(read_only=True) as db:
            ready = db.execute("""
                SELECT EXISTS (SELECT 1 FROM repair_jobs WHERE status = 'queued' AND available_at <= ?)
                    OR EXISTS (SELECT 1 FROM repair_jobs
                               WHERE status IN ('claimed', 'dispatched') AND lease_until <= ?)
            """, (now, now)).fetchone()[0]
        if not ready:
            return None

        with self._store._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            now = self._clock()
            recovered = self._recover_expired(db, now)
            claim = self._claim_ready(db, now)
        for report_id, attempt, phase, status in recovered:
            queue_event("queue.lease_recovered", report_id=report_id, attempt=attempt,
                        expired_phase=phase, status=status)
        if claim is not None:
            queue_event("queue.claimed", report_id=claim.report_id, attempt=claim.attempt_number,
                        lease_seconds=_LEASE_SECONDS)
        return claim

    @staticmethod
    def _claim_ready(db: sqlite3.Connection, now: float) -> Claim | None:
        job = db.execute("""
            SELECT j.report_id, j.attempt_number, j.max_attempts, r.snapshot_json,
                   r.description, r.expected_behavior, r.ai_notice_version,
                   a.status AS attempt_status
            FROM repair_jobs AS j JOIN reports AS r ON r.id = j.report_id
            LEFT JOIN repair_attempts AS a
              ON a.report_id = j.report_id AND a.number = j.attempt_number
            WHERE j.status = 'queued' AND j.available_at <= ?
            ORDER BY r.created_at, j.report_id LIMIT 1
        """, (now,)).fetchone()
        if job is None:
            return None

        report_id, number = job["report_id"], job["attempt_number"]
        if job["attempt_status"] != "reserved":
            number += 1
            if number > job["max_attempts"]:
                raise StorageError("A queued investigation has exhausted its attempt budget")
            db.execute("""
                INSERT INTO repair_attempts (report_id, number, status, reserved_at)
                VALUES (?, ?, 'reserved', ?)
            """, (report_id, number, now))
        token = uuid4().hex
        db.execute("""
            UPDATE repair_jobs SET status = 'claimed', attempt_number = ?, lease_token = ?, lease_until = ?
            WHERE report_id = ?
        """, (number, token, now + _LEASE_SECONDS, report_id))
        return Claim(report_id, number, token, job["snapshot_json"], job["description"],
                     job["expected_behavior"], job["ai_notice_version"])

    def dispatch(self, claim: Claim) -> bool:
        """Commit the dispatch before the adapter starts using the attempt."""
        with self._store._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            now = self._clock()
            accepted = self._owned_job(db, claim, "claimed", now) is not None
            if accepted:
                db.execute("UPDATE repair_jobs SET status = 'dispatched' WHERE report_id = ?", (claim.report_id,))
                db.execute("""
                    UPDATE repair_attempts SET status = 'dispatched', reason = NULL, dispatched_at = ?
                    WHERE report_id = ? AND number = ?
                """, (now, claim.report_id, claim.attempt_number))
        queue_event("queue.dispatched" if accepted else "queue.dispatch_ignored",
                    report_id=claim.report_id, attempt=claim.attempt_number)
        return accepted

    def renew(self, claim: Claim) -> bool:
        """Extend only a current claim so an expired worker cannot recover ownership."""
        with self._store._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            now = self._clock()
            return db.execute("""UPDATE repair_jobs SET lease_until = ?
                WHERE report_id = ? AND attempt_number = ? AND lease_token = ?
                  AND status IN ('claimed', 'dispatched') AND lease_until > ?""",
                (now + _LEASE_SECONDS, claim.report_id, claim.attempt_number, claim.token, now),
            ).rowcount == 1

    def finish(self, claim: Claim, outcome: WorkerOutcome, *, investigation_id: str | None = None,
               candidate_digest: str | None = None) -> bool:
        if investigation_id is not None and re.fullmatch(r"[0-9a-f]{32}", investigation_id) is None:
            raise ValueError("Invalid investigation ID")
        if outcome == "validated":
            if investigation_id is None or candidate_digest is None or re.fullmatch(r"[0-9a-f]{64}", candidate_digest) is None:
                raise ValueError("A validated result requires an investigation and candidate digest")
        elif candidate_digest is not None:
            raise ValueError("Only validated attempts may publish a candidate digest")
        expected = "claimed" if outcome in (
            "unsupported", "setup_failed", "source_mismatch", "no_ai_notice", "private_credentials",
        ) else "dispatched"
        with self._store._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            now = self._clock()
            job = self._owned_job(db, claim, expected, now)
            status = None if job is None else self._record_outcome(db, job, outcome, now)
            if status is not None and investigation_id is not None:
                db.execute("""UPDATE repair_attempts SET investigation_id = ?, candidate_digest = ?
                    WHERE report_id = ? AND number = ?""",
                    (investigation_id, candidate_digest, claim.report_id, claim.attempt_number))
        queue_event("queue.outcome" if status is not None else "queue.outcome_ignored",
                    report_id=claim.report_id, attempt=claim.attempt_number,
                    outcome=outcome, status=status)
        return status is not None

    def _record_outcome(self, db: sqlite3.Connection, job: sqlite3.Row,
                        outcome: WorkerOutcome, now: float) -> str:
        if outcome == "setup_failed":
            return self._retry_setup(db, job, outcome, now)
        if outcome in ("unsupported", "provider_declined", "source_mismatch", "no_ai_notice", "private_credentials"):
            reason = "no_matching_hint" if outcome == "unsupported" else outcome
            self._finish_attempt(db, job, "unsupported", reason, now)
            return self._release(db, job, "unsupported", reason, now)
        if outcome == "simulated_complete":
            self._finish_attempt(db, job, "succeeded", "simulation_only", now)
            return self._release(db, job, outcome, "simulation_only", now)
        if outcome == "validated":
            self._finish_attempt(db, job, "succeeded", "validated", now)
            return self._release(db, job, outcome, None, now)
        return self._retry_dispatched(db, job, outcome, now)

    @staticmethod
    def _owned_job(db: sqlite3.Connection, claim: Claim, status: str, now: float) -> sqlite3.Row | None:
        return db.execute(f"""
            SELECT j.*, a.pre_dispatch_retries {_ACTIVE_ATTEMPT}
            WHERE j.report_id = ? AND j.attempt_number = ?
              AND j.lease_token = ? AND j.status = ? AND j.lease_until > ?
        """, (claim.report_id, claim.attempt_number, claim.token, status, now)).fetchone()

    def _recover_expired(self, db: sqlite3.Connection, now: float) -> list[tuple[str, int, str, str]]:
        expired = db.execute(f"""
            SELECT j.*, a.pre_dispatch_retries {_ACTIVE_ATTEMPT}
            WHERE j.status IN ('claimed', 'dispatched') AND j.lease_until <= ?
        """, (now,)).fetchall()
        recovered = []
        for job in expired:
            phase = job["status"]
            if phase == "claimed":
                status = self._retry_setup(db, job, "setup_expired", now)
            else:
                status = self._retry_dispatched(db, job, "outcome_unknown", now)
            recovered.append((job["report_id"], job["attempt_number"], phase, status))
        return recovered

    def _retry_setup(self, db: sqlite3.Connection, job: sqlite3.Row, reason: str, now: float) -> str:
        if job["pre_dispatch_retries"] < _MAX_SETUP_RETRIES:
            db.execute("""
                UPDATE repair_attempts SET pre_dispatch_retries = pre_dispatch_retries + 1, reason = ?
                WHERE report_id = ? AND number = ?
            """, (reason, job["report_id"], job["attempt_number"]))
            return self._release(db, job, "queued", None, now + _RETRY_SECONDS)
        self._finish_attempt(db, job, "failed", reason, now)
        return self._release(db, job, "failed", reason, now)

    def _retry_dispatched(self, db: sqlite3.Connection, job: sqlite3.Row, reason: str, now: float) -> str:
        self._finish_attempt(db, job, "failed", reason, now)
        if job["attempt_number"] < job["max_attempts"]:
            return self._release(db, job, "queued", None, now + _RETRY_SECONDS)
        return self._release(db, job, "attempts_exhausted", reason, now)

    @staticmethod
    def _finish_attempt(db: sqlite3.Connection, job: sqlite3.Row,
                        status: str, reason: str, now: float) -> None:
        db.execute("""
            UPDATE repair_attempts SET status = ?, reason = ?, finished_at = ?
            WHERE report_id = ? AND number = ?
        """, (status, reason, now, job["report_id"], job["attempt_number"]))

    @staticmethod
    def _release(db: sqlite3.Connection, job: sqlite3.Row,
                 status: str, reason: str | None, available_at: float) -> str:
        db.execute("""
            UPDATE repair_jobs SET status = ?, reason = ?, available_at = ?,
                                   lease_token = NULL, lease_until = NULL
            WHERE report_id = ?
        """, (status, reason, available_at, job["report_id"]))
        return status
