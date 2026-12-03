"""Developer-only access to the local report inbox.

The local account and filesystem are trusted. The developer key protects this
service's entry points, not direct access to the database by that account.
"""

from collections.abc import Callable
from contextlib import contextmanager
from hashlib import sha256
from hmac import compare_digest
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
from time import time
from typing import Any

from repair import storage
from repair.diagnostics import matches_pinned_game, read_source_identity
from repair.previews import DEFAULT_LOCAL_ROOT, PreviewError, ValidatedArtifact, load_validated_artifact
from repair.validation import ValidationError, workspace_digest
from repair.verification import CURRENT_CANDIDATE, enqueue_preview, request_preview_stop
from repair.workspaces import WorkspaceError, open_candidate_workspace


DEFAULT_CREDENTIAL_PATH = Path(__file__).resolve().parents[1] / ".local" / "developer-key.json"
_KEY_PATTERN = re.compile(r"ggi_dev_[0-9a-f]{64}")
_HASH_PATTERN = re.compile(r"[0-9a-f]{64}")
_SUMMARY_COLUMNS = "r.id, r.created_at, r.description, r.expected_behavior, r.status"


class DeveloperCredentialError(RuntimeError):
    """Developer credentials are unavailable or cannot be initialized."""


class InvalidDeveloperKeyError(ValueError):
    """The supplied key does not grant developer access."""


class ReviewError(ValueError):
    """The requested review does not match an eligible candidate."""


def initialize_developer_key(path: Path | None = None) -> str:
    """Return a new key only after exclusively creating and flushing its hash."""
    target = DEFAULT_CREDENTIAL_PATH if path is None else Path(path)
    key = "ggi_dev_" + secrets.token_bytes(32).hex()
    document = {"schema_version": 1, "key_sha256": sha256(key.encode("ascii")).hexdigest()}
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        # Exclusive creation prevents concurrent setup from replacing a key.
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        raise DeveloperCredentialError("Developer credentials already exist; they were not replaced.") from None
    except OSError:
        raise DeveloperCredentialError("Could not create developer credentials.") from None
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(document, stream)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
    except OSError:
        # A partial file is never accepted for authentication. Leave it in place
        # so another setup cannot silently replace a credential after failure.
        raise DeveloperCredentialError(
            "Could not save developer credentials. Remove the incomplete credential file before retrying."
        ) from None
    return key


def _authenticate(key: str | None, credential_path: Path) -> None:
    if not isinstance(key, str) or _KEY_PATTERN.fullmatch(key.strip()) is None:
        raise InvalidDeveloperKeyError("Developer key is invalid.")
    try:
        with credential_path.open("r", encoding="utf-8") as stream:
            encoded = stream.read(1025)
        if len(encoded) > 1024:
            raise ValueError
        document = json.loads(encoded)
        if (
            not isinstance(document, dict)
            or set(document) != {"schema_version", "key_sha256"}
            or type(document["schema_version"]) is not int
            or document["schema_version"] != 1
            or not isinstance(document["key_sha256"], str)
            or _HASH_PATTERN.fullmatch(document["key_sha256"]) is None
        ):
            raise ValueError
    except (OSError, ValueError):
        raise DeveloperCredentialError(
            "Developer credentials are unavailable or invalid. See the developer inbox setup guide."
        ) from None
    if not compare_digest(sha256(key.strip().encode("ascii")).hexdigest(), document["key_sha256"]):
        raise InvalidDeveloperKeyError("Developer key is invalid.")


class DeveloperReportService:
    """Authenticate report access and explicit candidate review decisions."""

    def __init__(self, db_path: Path | None = None, *, credential_path: Path | None = None,
                 local_root: Path = DEFAULT_LOCAL_ROOT):
        self._db_path = Path(storage.default_database_path() if db_path is None else db_path)
        self._credential_path = Path(DEFAULT_CREDENTIAL_PATH if credential_path is None else credential_path)
        self._local_root = local_root

    def authenticate(self, key: str | None) -> None:
        _authenticate(key, self._credential_path)

    @contextmanager
    def _connection(self, key: str | None, *, write: bool = False):
        self.authenticate(key)
        db = None
        try:
            # as_uri escapes spaces, '#' and '?' in local paths. Do not construct
            # ReportStore here: its initializer creates/migrates the database.
            uri = self._db_path.resolve().as_uri() + ("?mode=rw" if write else "?mode=ro")
            db = sqlite3.connect(uri, uri=True, timeout=2.0)
            db.row_factory = sqlite3.Row
            with db:
                db.execute("PRAGMA foreign_keys = ON")
                db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                version = db.execute("PRAGMA user_version").fetchone()[0]
                if version not in (2, 3, 4, 5, 6, 7, 8, storage.DATABASE_VERSION):
                    raise storage.SchemaVersionError("Unsupported report database schema; no migration was performed.")
                yield db, version
        except (sqlite3.Error, OSError):
            raise storage.StorageError("Report storage is unavailable; try again in a moment.") from None
        finally:
            if db is not None:
                db.close()

    def list_reports(self, key: str | None) -> list[dict[str, Any]]:
        with self._connection(key) as (db, version):
            columns, tables = _report_selection(version)
            rows = db.execute(
                f"SELECT {columns} FROM {tables} ORDER BY r.created_at DESC, r.id DESC"
            ).fetchall()
        return [dict(row) for row in rows]

    def list_dashboard_reports(self, key: str | None, *, validated_only: bool = True) -> list[dict[str, Any]]:
        with self._connection(key) as (db, version):
            columns, tables = _report_selection(version)
            decision = "NULL AS decision"
            if version >= 6:
                tables += """ LEFT JOIN repair_attempts AS a
                    ON a.report_id = r.id AND a.number = j.attempt_number
                    LEFT JOIN candidate_reviews AS d
                    ON d.report_id = r.id AND d.candidate_digest = a.candidate_digest AND j.status = 'validated'"""
                decision = "d.decision"
            query = f"SELECT {columns}, {decision} FROM {tables}"
            if validated_only:
                query += " WHERE j.status = 'validated'" if version >= 3 else " WHERE 0"
            rows = db.execute(query + " ORDER BY r.created_at DESC, r.id DESC").fetchall()
        return [dict(row) for row in rows]

    def dashboard_attempts(self, key: str | None, report_id: str) -> list[dict[str, Any]]:
        with self._connection(key) as (db, version):
            if version < 3:
                return []
            evidence = ", investigation_id, candidate_digest" if version >= 4 else ""
            rows = db.execute(f"""SELECT number, status, reason{evidence} FROM repair_attempts
                WHERE report_id = ? ORDER BY number DESC""", (report_id,)).fetchall()
        return [dict(row) for row in rows]

    def get_report(self, key: str | None, report_id: str, *,
                   checkpoint: Callable[[], None] | None = None) -> dict[str, Any] | None:
        with self._connection(key) as (db, version):
            if not isinstance(report_id, str) or not report_id.strip() or len(report_id) > 128:
                raise ValueError("Report unavailable.")
            columns, tables = _report_selection(version)
            row = db.execute(
                f"SELECT {columns}, r.snapshot_json FROM {tables} WHERE r.id = ?",
                (report_id.strip(),),
            ).fetchone()
            candidate = _review_candidate(db, version, report_id.strip()) if row is not None else None
        if row is None:
            return None
        result = dict(row)
        try:
            result["snapshot"] = json.loads(result.pop("snapshot_json"))
            if not isinstance(result["snapshot"], dict):
                raise ValueError
        except (ValueError, TypeError):
            raise storage.StorageError("Report storage contains unreadable diagnostic data.") from None
        if candidate is not None:
            review = dict(candidate)
            try:
                artifact, diff = self._load_review_artifact(candidate, checkpoint=checkpoint)
            except ReviewError as error:
                review["evidence_error"] = str(error)
            else:
                review.update(revision=artifact.revision, image_id=artifact.image_id,
                              diff=diff, checks=_check_summary(artifact.checks))
            result["candidate"] = review
        return result

    def start_preview(self, key: str | None, report_id: str, *, expected_digest: str) -> None:
        with self._connection(key) as (db, version):
            _require_developer_previews(version)
            candidate = _review_candidate(db, version, report_id)
            _check_candidate(candidate, expected_digest)
        assert candidate is not None
        self._load_review_artifact(candidate)
        with self._connection(key, write=True) as (db, version):
            _require_developer_previews(version)
            enqueue_preview(db, report_id, now=time(), expected_digest=expected_digest)

    def preview_state(self, key: str | None, report_id: str) -> dict[str, Any] | None:
        with self._connection(key) as (db, version):
            _require_developer_previews(version)
            preview = db.execute(f"""SELECT p.id, p.status, p.expires_at,
                    CASE WHEN p.status = 'ready' AND p.expires_at > ? THEN p.password END AS password
                FROM candidate_previews AS p
                WHERE p.report_id = ? AND p.audience = 'developer' AND EXISTS (
                    SELECT 1 {CURRENT_CANDIDATE} AND r.id = p.report_id
                        AND a.number = p.attempt_number AND a.candidate_digest = p.candidate_digest
                )
                ORDER BY p.rowid DESC LIMIT 1""", (time(), report_id)).fetchone()
            return dict(preview) if preview else None

    def stop_preview(self, key: str | None, report_id: str, preview_id: str) -> None:
        with self._connection(key, write=True) as (db, version):
            _require_developer_previews(version)
            request_preview_stop(db, report_id, preview_id)

    def _load_review_artifact(self, candidate: sqlite3.Row, *,
                              checkpoint: Callable[[], None] | None = None) -> tuple[ValidatedArtifact, str]:
        try:
            artifact = load_validated_artifact(candidate["investigation_id"], local_root=self._local_root,
                                               checkpoint=checkpoint)
            with open_candidate_workspace(artifact.files, revision=artifact.revision, profile=artifact.profile,
                                          checkpoint=checkpoint) as workspace:
                if checkpoint is not None:
                    checkpoint()
                if artifact.digest != candidate["candidate_digest"] or workspace_digest(workspace.path) != artifact.digest:
                    raise ReviewError("The candidate no longer matches the validated report digest.")
                return artifact, workspace.diff
        except (OSError, PreviewError, WorkspaceError, ValidationError) as error:
            raise ReviewError(f"Candidate evidence is unavailable. {error}") from None

    def record_decision(self, key: str | None, report_id: str, decision: str, *,
                        expected_digest: str | None = None) -> dict[str, Any]:
        with self._connection(key) as (db, version):
            if not isinstance(report_id, str) or not report_id.strip() or len(report_id) > 128:
                raise ReviewError("Report unavailable.")
            report_id = report_id.strip()
            if decision not in ("approved", "rejected"):
                raise ReviewError("Invalid review decision.")
            candidate = _review_candidate(db, version, report_id)
            previous = _decision_result(candidate, decision, expected_digest)
            if previous is not None:
                return previous
            if version < 8:
                raise ReviewError("Start the game or worker first to upgrade the report database.")
        assert candidate is not None
        artifact, _ = self._load_review_artifact(candidate)
        try:
            with open_candidate_workspace(revision=artifact.revision) as baseline:
                if not matches_pinned_game(read_source_identity()["digest"], baseline.path):
                    raise ReviewError("The live game has changed since this candidate was tested.")
        except (OSError, ValueError, WorkspaceError) as error:
            if isinstance(error, ReviewError):
                raise
            raise ReviewError("Could not verify the current game source.") from None
        with self._connection(key, write=True) as (db, version):
            current = _review_candidate(db, version, report_id)
            previous = _decision_result(current, decision, expected_digest)
            if previous is not None:
                return previous
            assert current is not None
            fields = ("investigation_id", "candidate_digest")
            if any(current[field] != candidate[field] for field in fields):
                raise ReviewError("This report's validated candidate has changed. Review it again.")
            created_at = storage._utc_now()
            db.execute("""INSERT INTO candidate_reviews(report_id, candidate_digest, decision, created_at)
                VALUES (?, ?, ?, ?)""", (report_id, artifact.digest, decision, created_at))
            return {"report_id": report_id, "candidate_digest": artifact.digest,
                    "decision": decision, "created_at": created_at}


def _review_candidate(db: sqlite3.Connection, version: int, report_id: str) -> sqlite3.Row | None:
    if version < 4:
        return None
    feedback = ("LEFT JOIN candidate_feedback AS f ON f.report_id = c.report_id "
                "AND f.candidate_digest = c.candidate_digest") if version >= 5 else ""
    feedback_columns = "f.verdict AS feedback, f.preview_id" if feedback else "NULL AS feedback, NULL AS preview_id"
    review = ("LEFT JOIN candidate_reviews AS d ON d.report_id = c.report_id "
              "AND d.candidate_digest = c.candidate_digest") if version >= 6 else ""
    review_columns = "d.decision, d.created_at AS decided_at" if review else "NULL AS decision, NULL AS decided_at"
    return db.execute(f"""WITH c AS (
        SELECT r.id AS report_id, a.number AS attempt_number, a.investigation_id, a.candidate_digest
        {CURRENT_CANDIDATE} AND r.id = ?
    ) SELECT c.*, {feedback_columns}, {review_columns} FROM c {feedback} {review}""", (report_id,)).fetchone()


def _require_developer_previews(version: int) -> None:
    if version < 9:
        raise ReviewError("Start the game or worker first to upgrade the report database.")


def _check_candidate(candidate: sqlite3.Row | None, expected_digest: str | None) -> None:
    if candidate is None:
        raise ReviewError("A validated candidate is required.")
    if expected_digest is not None and candidate["candidate_digest"] != expected_digest:
        raise ReviewError("This report's validated candidate has changed. Review it again.")


def _decision_result(candidate: sqlite3.Row | None, decision: str,
                     expected_digest: str | None) -> dict[str, Any] | None:
    _check_candidate(candidate, expected_digest)
    assert candidate is not None
    if candidate["decision"] is None:
        return None
    if candidate["decision"] != decision:
        raise ReviewError("A different decision was already saved for this candidate.")
    return {"report_id": candidate["report_id"], "candidate_digest": candidate["candidate_digest"],
            "decision": decision, "created_at": candidate["decided_at"]}


def _check_summary(checks: dict[str, dict]) -> dict:
    summary = {}
    for label, result in checks.items():
        entry = {"status": result["status"], "exit_code": result["exit_code"]}
        report = result.get("report")
        if isinstance(report, dict) and isinstance(report.get("cases"), list):
            for outcome in ("passed", "assertion_failure"):
                entry[outcome] = sum(
                    isinstance(case, dict) and case.get("outcome") == outcome for case in report["cases"]
                )
        summary[label] = entry
    return summary


def _report_selection(version: int) -> tuple[str, str]:
    if version == 2:
        return f"{_SUMMARY_COLUMNS}, {storage.LEGACY_PROGRESS_COLUMNS}", "reports AS r"
    return f"{_SUMMARY_COLUMNS}, {storage.REPORT_PROGRESS_COLUMNS}", f"reports AS r {storage.REPORT_PROGRESS_JOIN}"
