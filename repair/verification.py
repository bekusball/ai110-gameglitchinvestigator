"""Store owner-scoped preview requests and feedback for one exact candidate."""

from dataclasses import dataclass
from time import time
from uuid import uuid4

from repair.storage import ReportStore


PREVIEW_SECONDS = 600
_ACTIVE = "('queued', 'starting', 'ready', 'stopping')"
CURRENT_CANDIDATE = """
    FROM repair_jobs AS j JOIN repair_attempts AS a
      ON a.report_id = j.report_id AND a.number = j.attempt_number
    JOIN reports AS r ON r.id = j.report_id
    WHERE j.status = 'validated' AND a.status = 'succeeded'
      AND a.candidate_digest IS NOT NULL AND a.investigation_id IS NOT NULL
"""


class VerificationError(ValueError):
    """The requested action is unavailable for the report or preview."""


@dataclass(frozen=True)
class PreviewRequest:
    id: str
    investigation_id: str
    candidate_digest: str
    expires_at: float


def enqueue_preview(db, report_id: str, *, now: float, owner_id: str | None = None,
                    expected_digest: str | None = None) -> None:
    """Reserve the shared preview slot within an authenticated write transaction."""
    audience = "developer" if owner_id is None else "player"
    owner_filter = "" if owner_id is None else " AND r.owner_id = ?"
    params = (report_id,) if owner_id is None else (report_id, owner_id)
    candidate = db.execute(f"""SELECT a.number, a.candidate_digest {CURRENT_CANDIDATE}
        AND r.id = ?{owner_filter}""", params).fetchone()
    if candidate is None:
        raise VerificationError("No validated candidate is available for this report.")
    if expected_digest is not None and candidate["candidate_digest"] != expected_digest:
        raise VerificationError("This report's validated candidate has changed. Review it again.")
    if audience == "player" and db.execute(
        "SELECT 1 FROM candidate_feedback WHERE report_id = ?", (report_id,),
    ).fetchone():
        raise VerificationError("Feedback has already been saved for this candidate.")
    active = db.execute(
        f"SELECT report_id, audience, candidate_digest FROM candidate_previews WHERE status IN {_ACTIVE}",
    ).fetchone()
    if active is not None:
        if tuple(active) == (report_id, audience, candidate["candidate_digest"]):
            return
        raise VerificationError("A preview is already in use. Try again once it closes.")
    db.execute("""INSERT INTO candidate_previews
        (id, report_id, attempt_number, candidate_digest, status, created_at, audience)
        VALUES (?, ?, ?, ?, 'queued', ?, ?)""",
        (uuid4().hex, report_id, candidate["number"], candidate["candidate_digest"], now, audience))


def request_preview_stop(db, report_id: str, preview_id: str, *, owner_id: str | None = None) -> None:
    audience = "developer" if owner_id is None else "player"
    owner_filter = "" if owner_id is None else " AND EXISTS (SELECT 1 FROM reports WHERE id = ? AND owner_id = ?)"
    params = (preview_id, report_id, audience)
    if owner_id is not None:
        params += (report_id, owner_id)
    db.execute(f"""UPDATE candidate_previews SET password = NULL,
        status = CASE WHEN status = 'queued' THEN 'closed' ELSE 'stopping' END
        WHERE id = ? AND report_id = ? AND audience = ? AND status IN ('queued', 'starting', 'ready')
        {owner_filter}""", params)


class VerificationStore:
    def __init__(self, reports: ReportStore, *, clock=time):
        self._reports = reports
        self._clock = clock

    def start(self, owner_id: str, report_id: str) -> None:
        with self._reports._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            enqueue_preview(db, report_id, now=self._clock(), owner_id=owner_id)

    def player_state(self, owner_id: str, report_id: str) -> dict | None:
        with self._reports._connection(read_only=True) as db:
            row = db.execute("""SELECT p.id, p.status, p.ready_at, p.expires_at,
                    CASE WHEN p.status = 'ready' AND p.expires_at > ?
                         THEN p.password END AS password,
                    f.verdict, d.decision
                FROM reports AS r
                LEFT JOIN candidate_previews AS p ON p.id = (
                    SELECT id FROM candidate_previews WHERE report_id = r.id AND audience = 'player'
                    ORDER BY rowid DESC LIMIT 1
                )
                LEFT JOIN candidate_feedback AS f ON f.report_id = r.id
                LEFT JOIN candidate_reviews AS d ON d.report_id = r.id
                    AND d.candidate_digest = f.candidate_digest AND f.verdict = 'resolved'
                    AND d.decision = 'approved'
                    AND EXISTS (
                        SELECT 1 FROM repair_jobs AS j
                        JOIN repair_attempts AS a
                            ON a.report_id = j.report_id AND a.number = j.attempt_number
                        WHERE j.report_id = r.id AND j.status = 'validated' AND a.status = 'succeeded'
                            AND a.candidate_digest = f.candidate_digest
                    )
                WHERE r.id = ? AND r.owner_id = ?""", (self._clock(), report_id, owner_id)).fetchone()
        return dict(row) if row else None

    def stop(self, owner_id: str, report_id: str, preview_id: str) -> None:
        with self._reports._connection() as db:
            request_preview_stop(db, report_id, preview_id, owner_id=owner_id)

    def save_feedback(self, owner_id: str, report_id: str, preview_id: str, verdict: str) -> None:
        if verdict not in {"resolved", "still_broken"}:
            raise VerificationError("Choose a valid feedback outcome.")
        with self._reports._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            preview = db.execute(f"""SELECT p.candidate_digest FROM candidate_previews AS p
                WHERE p.id = ? AND p.audience = 'player' AND p.ready_at IS NOT NULL AND EXISTS (
                    SELECT 1 {CURRENT_CANDIDATE} AND r.id = p.report_id AND a.number = p.attempt_number
                    AND a.candidate_digest = p.candidate_digest AND r.id = ? AND r.owner_id = ?
                )""", (preview_id, report_id, owner_id)).fetchone()
            if preview is None:
                raise VerificationError("Open this report's validated preview before saving feedback.")
            previous = db.execute("SELECT preview_id, verdict FROM candidate_feedback WHERE report_id = ?",
                                  (report_id,)).fetchone()
            if previous is not None:
                if (previous["preview_id"], previous["verdict"]) != (preview_id, verdict):
                    raise VerificationError("Feedback has already been saved for this candidate.")
                return
            # Discard a newer queued request if feedback was submitted from an earlier session.
            db.execute("""UPDATE candidate_previews SET password = NULL,
                status = CASE WHEN status = 'queued' THEN 'closed' ELSE 'stopping' END
                WHERE report_id = ? AND audience = 'player'
                    AND status IN ('queued', 'starting', 'ready')""", (report_id,))
            db.execute("""INSERT INTO candidate_feedback (report_id, preview_id, candidate_digest, verdict, created_at)
                VALUES (?, ?, ?, ?, ?)""", (report_id, preview_id, preview["candidate_digest"], verdict, self._clock()))

    def claim(self) -> PreviewRequest | None:
        with self._reports._connection(read_only=True) as db:
            if db.execute("SELECT 1 FROM candidate_previews WHERE status = 'queued'").fetchone() is None:
                return None
        with self._reports._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            preview = db.execute("""SELECT p.id, a.investigation_id, p.candidate_digest
                FROM candidate_previews AS p
                JOIN repair_attempts AS a ON a.report_id = p.report_id AND a.number = p.attempt_number
                JOIN repair_jobs AS j ON j.report_id = p.report_id AND j.attempt_number = p.attempt_number
                WHERE p.status = 'queued' AND j.status = 'validated'
                  AND a.candidate_digest = p.candidate_digest""").fetchone()
            if preview is None:
                db.execute("UPDATE candidate_previews SET status = 'failed' WHERE status = 'queued'")
                return None
            expires_at = self._clock() + PREVIEW_SECONDS
            db.execute("UPDATE candidate_previews SET status = 'starting', expires_at = ? WHERE id = ?",
                       (expires_at, preview["id"]))
            return PreviewRequest(preview["id"], preview["investigation_id"], preview["candidate_digest"], expires_at)

    def ready(self, preview_id: str, password: str) -> bool:
        with self._reports._connection() as db:
            now = self._clock()
            return db.execute("""UPDATE candidate_previews SET status = 'ready', ready_at = ?, password = ?
                WHERE id = ? AND status = 'starting' AND expires_at > ?""",
                (now, password, preview_id, now)).rowcount == 1

    def status(self, preview_id: str) -> str:
        with self._reports._connection(read_only=True) as db:
            row = db.execute("SELECT status FROM candidate_previews WHERE id = ?", (preview_id,)).fetchone()
        return row["status"] if row else "closed"

    def revoke(self, preview_id: str) -> None:
        with self._reports._connection() as db:
            db.execute("""UPDATE candidate_previews SET status = 'stopping', password = NULL
                WHERE id = ? AND status IN ('starting', 'ready')""", (preview_id,))

    def finish(self, preview_id: str, status: str) -> None:
        if status not in ("closed", "expired", "failed"):
            raise ValueError("Invalid preview result")
        with self._reports._connection() as db:
            db.execute("""UPDATE candidate_previews SET status = ?, password = NULL
                WHERE id = ? AND status IN ('starting', 'ready', 'stopping')""", (status, preview_id))

    def interrupted_sessions(self) -> list[str]:
        active = "status IN ('starting', 'ready', 'stopping')"
        with self._reports._connection(read_only=True) as db:
            if db.execute(f"SELECT 1 FROM candidate_previews WHERE {active}").fetchone() is None:
                return []
        with self._reports._connection() as db:
            return [row[0] for row in db.execute(f"""UPDATE candidate_previews
                SET status = 'stopping', password = NULL WHERE {active} RETURNING id""")]
