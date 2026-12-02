"""Player-facing access to saved bug reports."""

from hashlib import sha256
import re
import secrets
from typing import Any

from repair.diagnostics import MAX_EVENTS
from repair.storage import ReportStore
from repair.verification import VerificationStore


_RECOVERY_CODE = re.compile(r"ggi_[0-9a-f]{64}")
_PRIVATE_CREDENTIAL = re.compile(r"ggi_(?:dev_)?[0-9a-f]{64}|sk-(?:proj-|svcacct-)?[A-Za-z0-9_-]{20,}")
_REPORT_FIELDS = (
    "id", "created_at", "description", "expected_behavior", "status",
    "investigation_status", "investigation_reason",
)


class InvalidRecoveryCodeError(ValueError):
    """The code does not grant access to a report history."""


def _digest(code: str) -> bytes:
    return sha256(code.encode("ascii")).digest()


def _summary(report: dict[str, Any]) -> dict[str, str | None]:
    return {field: report[field] for field in _REPORT_FIELDS}


def reject_pasted_credentials(snapshot, *text_fields):
    events = snapshot.get("events") if isinstance(snapshot, dict) else None
    # The snapshot validator handles shape and bounds. A hint is its only
    # free-text field, so it and the submitted text get the same check.
    hints = (
        event.get("displayed_hint") for event in events[-MAX_EVENTS:]
        if isinstance(event, dict)
    ) if isinstance(events, list) else ()
    for text in (*text_fields, *hints):
        if isinstance(text, str) and _PRIVATE_CREDENTIAL.search(text):
            raise ValueError("Remove the recovery code or other private credentials before submitting the report")


class ReportService:
    def __init__(self, store: ReportStore):
        self._store = store

    def create_identity(self) -> str:
        """Return a new recovery code after its hash is durably stored."""
        code = "ggi_" + secrets.token_bytes(32).hex()
        self._store.create_player(recovery_code_hash=_digest(code))
        return code

    def _owner_id(self, recovery_code: str | None) -> str:
        if isinstance(recovery_code, str):
            code = recovery_code.strip()
            if _RECOVERY_CODE.fullmatch(code):
                owner_id = self._store.find_player_by_recovery_hash(_digest(code))
                if owner_id is not None:
                    return owner_id
        raise InvalidRecoveryCodeError("Recovery code is invalid")

    def submit_report(self, recovery_code: str | None, *, submission_id, description,
                      snapshot, expected_behavior="", ai_notice_version=0) -> dict[str, str | None]:
        owner_id = self._owner_id(recovery_code)
        reject_pasted_credentials(snapshot, submission_id, description, expected_behavior)
        report = self._store.submit_report(
            owner_id=owner_id, submission_id=submission_id, description=description,
            snapshot=snapshot, expected_behavior=expected_behavior, ai_notice_version=ai_notice_version,
        )
        return _summary(report)

    def list_reports(self, recovery_code: str | None) -> list[dict[str, str | None]]:
        owner_id = self._owner_id(recovery_code)
        return [_summary(report) for report in self._store.list_reports(owner_id)]

    def get_report(self, recovery_code: str | None, report_id: str) -> dict[str, str | None] | None:
        owner_id = self._owner_id(recovery_code)
        report = self._store.get_report(owner_id, report_id)
        return _summary(report) if report is not None else None

    def preview_state(self, recovery_code: str | None, report_id: str) -> dict | None:
        return VerificationStore(self._store).player_state(self._owner_id(recovery_code), report_id)

    def start_preview(self, recovery_code: str | None, report_id: str) -> None:
        VerificationStore(self._store).start(self._owner_id(recovery_code), report_id)

    def stop_preview(self, recovery_code: str | None, report_id: str, preview_id: str) -> None:
        VerificationStore(self._store).stop(self._owner_id(recovery_code), report_id, preview_id)

    def save_feedback(self, recovery_code: str | None, report_id: str, preview_id: str, verdict: str) -> None:
        VerificationStore(self._store).save_feedback(self._owner_id(recovery_code), report_id, preview_id, verdict)
