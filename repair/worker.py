"""Run one investigation job outside the Streamlit process."""

import json
from typing import Any, Protocol

from repair.jobs import RepairQueue, WorkerOutcome
from repair.queue_log import queue_event


class InvestigationAdapter(Protocol):
    def supports(self, snapshot: dict[str, Any]) -> bool: ...
    def simulate(self, snapshot: dict[str, Any]) -> bool: ...


class DemoHintAdapter:
    """Demonstrate attempt processing using the game's captured hint messages."""

    def supports(self, snapshot: dict[str, Any]) -> bool:
        reversed_messages = {
            "Too High": "Go HIGHER!",
            "Too Low": "Go LOWER!",
        }
        for event in snapshot["events"]:
            if event["kind"] != "guess_submitted" or event["outcome"] not in reversed_messages:
                continue
            hint = event["displayed_hint"]
            if hint is not None and hint.removeprefix("📈 ").removeprefix("📉 ") == reversed_messages[event["outcome"]]:
                return True
        return False

    def simulate(self, snapshot: dict[str, Any]) -> bool:
        # Evidence matching is the entire simulated investigation in step 07.
        return True


def process_one(queue: RepairQueue, adapter: InvestigationAdapter | None = None, *,
                show_payloads: bool = False) -> bool:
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
    queue_event("worker.received", **delivery, **({"snapshot": snapshot} if show_payloads else {}))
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
