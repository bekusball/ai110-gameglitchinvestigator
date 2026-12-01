"""Developer-only access to the local report inbox.

The local account and filesystem are trusted. The developer key protects this
service's entry points, not direct access to the database by that account.
"""

from contextlib import contextmanager
from hashlib import sha256
from hmac import compare_digest
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
from typing import Any

from repair import storage


DEFAULT_CREDENTIAL_PATH = Path(__file__).resolve().parents[1] / ".local" / "developer-key.json"
_KEY_PATTERN = re.compile(r"ggi_dev_[0-9a-f]{64}")
_HASH_PATTERN = re.compile(r"[0-9a-f]{64}")
_SUMMARY_COLUMNS = "r.id, r.created_at, r.description, r.expected_behavior, r.status"


class DeveloperCredentialError(RuntimeError):
    """Developer credentials are unavailable or cannot be initialized."""


class InvalidDeveloperKeyError(ValueError):
    """The supplied key does not grant developer access."""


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
    """Authenticate each request, then read only explicitly selected report fields."""

    def __init__(self, db_path: Path | None = None, *, credential_path: Path | None = None):
        self._db_path = Path(storage.DEFAULT_DB_PATH if db_path is None else db_path)
        self._credential_path = Path(DEFAULT_CREDENTIAL_PATH if credential_path is None else credential_path)

    @contextmanager
    def _connection(self, key: str | None):
        _authenticate(key, self._credential_path)
        db = None
        try:
            # as_uri escapes spaces, '#' and '?' in local paths. Do not construct
            # ReportStore here: its initializer creates/migrates the database.
            uri = self._db_path.resolve().as_uri() + "?mode=ro"
            db = sqlite3.connect(uri, uri=True, timeout=2.0)
            db.row_factory = sqlite3.Row
            db.execute("BEGIN")
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version not in (2, 3, 4, 5, 6, storage.DATABASE_VERSION):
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

    def get_report(self, key: str | None, report_id: str) -> dict[str, Any] | None:
        with self._connection(key) as (db, version):
            if not isinstance(report_id, str) or not report_id.strip() or len(report_id) > 128:
                raise ValueError("Report unavailable.")
            columns, tables = _report_selection(version)
            row = db.execute(
                f"SELECT {columns}, r.snapshot_json FROM {tables} WHERE r.id = ?",
                (report_id.strip(),),
            ).fetchone()
        if row is None:
            return None
        result = dict(row)
        try:
            result["snapshot"] = json.loads(result.pop("snapshot_json"))
            if not isinstance(result["snapshot"], dict):
                raise ValueError
        except (ValueError, TypeError):
            raise storage.StorageError("Report storage contains unreadable diagnostic data.") from None
        return result


def _report_selection(version: int) -> tuple[str, str]:
    if version == 2:
        return f"{_SUMMARY_COLUMNS}, {storage.LEGACY_PROGRESS_COLUMNS}", "reports AS r"
    return f"{_SUMMARY_COLUMNS}, {storage.REPORT_PROGRESS_COLUMNS}", f"reports AS r {storage.REPORT_PROGRESS_JOIN}"
