"""Run one investigation job outside the Streamlit process."""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
import json
from pathlib import Path
from threading import Event, Thread
from typing import Any, Protocol

from repair.diagnostics import matches_pinned_game, repair_observations
from repair.investigation import GameReport, RepairProvider, run_investigation
from repair.jobs import Claim, RepairQueue, WorkerOutcome
from repair.proposal_policy import contains_credential
from repair.queue_log import queue_event
from repair.reporting import reject_pasted_credentials
from repair.storage import AI_NOTICE_VERSION, StorageBusyError, StorageError
from repair.workspaces import WorkspaceError, open_candidate_workspace


_HEARTBEAT_SECONDS = 10
_REVERSED_HINTS = {"Too High": "Go HIGHER!", "Too Low": "Go LOWER!"}


def _has_reversed_hint(snapshot: dict[str, Any]) -> bool:
    for event in snapshot["events"]:
        if event["kind"] != "guess_submitted":
            continue
        outcome = event["outcome"]
        expected = _REVERSED_HINTS.get(outcome)
        hint = event["displayed_hint"]
        if expected is not None and hint is not None and hint.removeprefix("📈 ").removeprefix("📉 ") == expected:
            return True
    return False


class InvestigationAdapter(Protocol):
    def supports(self, snapshot: dict[str, Any]) -> bool: ...
    def simulate(self, snapshot: dict[str, Any]) -> bool: ...


class DemoHintAdapter:
    """Demonstrate attempt processing using the game's captured hint messages."""

    def supports(self, snapshot: dict[str, Any]) -> bool:
        return _has_reversed_hint(snapshot)

    def simulate(self, snapshot: dict[str, Any]) -> bool:
        # Evidence matching is the entire simulated investigation in step 07.
        return True


@contextmanager
def _heartbeat(queue: RepairQueue, claim: Claim) -> Iterator[None]:
    stopped = Event()

    def renew() -> None:
        while not stopped.wait(_HEARTBEAT_SECONDS):
            try:
                if not queue.renew(claim):
                    return
            except StorageBusyError:
                continue
            except StorageError:
                return

    thread = Thread(target=renew, name="repair-lease")
    thread.start()
    try:
        yield
    finally:
        stopped.set()
        thread.join()


def _process_live(queue: RepairQueue, claim: Claim, snapshot: dict[str, Any],
                  provider_factory: Callable[[], RepairProvider], local_root: Path) -> None:
    if claim.ai_notice_version != AI_NOTICE_VERSION:
        queue.finish(claim, "no_ai_notice")
        return
    try:
        reject_pasted_credentials(snapshot, claim.description, claim.expected_behavior)
    except ValueError:
        queue.finish(claim, "private_credentials")
        return
    try:
        report = GameReport(claim.description, claim.expected_behavior, repair_observations(snapshot))
        snapshot_digest = snapshot["source"]["digest"]
    except (KeyError, TypeError, AttributeError, ValueError):
        queue.finish(claim, "setup_failed")
        return
    dispatched = False

    def dispatch() -> bool:
        nonlocal dispatched
        dispatched = queue.dispatch(claim)
        return dispatched

    with _heartbeat(queue, claim):
        try:
            with open_candidate_workspace() as baseline:
                matches_baseline = matches_pinned_game(snapshot_digest, baseline.path)
            if not matches_baseline:
                queue.finish(claim, "source_mismatch")
                return
            record, _ = run_investigation(
                report, provider_factory(), evidence_dir=local_root / "ai-investigations",
                validation_dir=local_root / "validation", before_request=dispatch,
            )
        except (OSError, ValueError, WorkspaceError):
            queue.finish(claim, "generation_error" if dispatched else "setup_failed")
            return
        if not dispatched:
            if record.status != "claim_lost":
                queue_event("worker.preflight_failed", report_id=claim.report_id, reason=record.reason)
                queue.finish(claim, "setup_failed")
            return
        outcome: WorkerOutcome
        if record.status == "validated" and record.candidate_digest is not None:
            outcome = "validated"
        elif record.status == "unsupported":
            outcome = "provider_declined"
        elif record.status == "validation_rejected":
            outcome = "failed_checks"
        else:
            outcome = "generation_error"
        queue.finish(claim, outcome, investigation_id=record.run_id,
                     candidate_digest=record.candidate_digest if outcome == "validated" else None)
        if outcome in ("generation_error", "failed_checks"):
            queue_event("worker.investigation_failed", report_id=claim.report_id, reason=record.reason)


def process_one(queue: RepairQueue, adapter: InvestigationAdapter | None = None, *,
                show_payloads: bool = False, provider_factory: Callable[[], RepairProvider] | None = None,
                local_root: Path | None = None) -> bool:
    """Handle at most one job claim. Keep adapter calls outside transactions."""
    active_adapter = DemoHintAdapter() if adapter is None else adapter
    claim = queue.claim_next()
    if claim is None:
        return False
    delivery = {
        "report_id": claim.report_id,
        "attempt": claim.attempt_number,
        "snapshot_chars": len(claim.snapshot_json),
    }
    try:
        snapshot = json.loads(claim.snapshot_json)
    except (ValueError, TypeError, RecursionError):
        queue_event("worker.received", **delivery, invalid_snapshot=True)
        queue.finish(claim, "setup_failed")
        return True
    log_snapshot = show_payloads and not contains_credential(claim.snapshot_json)
    queue_event("worker.received", **delivery, **({"snapshot": snapshot} if log_snapshot else {}))
    if provider_factory is not None:
        _process_live(queue, claim, snapshot, provider_factory, local_root or Path(__file__).resolve().parents[1] / ".local")
        return True
    try:
        supported = active_adapter.supports(snapshot)
    except Exception:
        # Record a fixed reason rather than publishing adapter or snapshot data.
        queue.finish(claim, "setup_failed")
        return True
    if not supported:
        queue.finish(claim, "unsupported")
        return True
    if queue.dispatch(claim):
        outcome: WorkerOutcome
        try:
            outcome = "simulated_complete" if active_adapter.simulate(snapshot) else "failed_checks"
        except Exception:
            outcome = "generation_error"
        queue.finish(claim, outcome)
    return True
