from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from threading import Event
from time import monotonic, sleep

import pytest

from repair import preview_worker, storage
from repair.jobs import RepairQueue
from repair.previews import PREVIEW_URL, PreviewSession
from repair.reporting import ReportService
from repair.verification import VerificationStore
from test_repair_jobs import snapshot

DIGEST = "b" * 64


@pytest.fixture
def reports(tmp_path, monkeypatch):
    store = storage.ReportStore(tmp_path / "reports.sqlite3")
    monkeypatch.setenv("GGI_REPORT_DATABASE", str(store.path))
    service = ReportService(store)
    return store, service, service.create_identity()


def submit(service, code, *, packet=None, submission_id="first"):
    return service.submit_report(
        code, submission_id=submission_id, description="The hint was reversed.",
        snapshot=snapshot(90, hint="📈 Go HIGHER!") if packet is None else packet,
    )["id"]


def validate_next(store):
    queue = RepairQueue(store)
    claim = queue.claim_next()
    assert claim is not None and queue.dispatch(claim)
    assert queue.finish(claim, "validated", investigation_id=claim.token, candidate_digest=DIGEST)


def test_worker_wipes_credentials_and_reconciles_only_recorded_preview(reports, monkeypatch):
    store, service, owner = reports
    report_id = submit(service, owner)
    validate_next(store)
    verification = VerificationStore(store)
    service.start_preview(owner, report_id)
    opened = Event()
    cleaned = Event()

    @contextmanager
    def preview(run_id, **kwargs):
        assert kwargs["expected_digest"] == DIGEST
        opened.set()
        try:
            yield PreviewSession(PREVIEW_URL, "preview", "ephemeral-test-password")
        finally:
            cleaned.set()

    monkeypatch.setattr(preview_worker, "open_candidate_preview", preview)
    with ThreadPoolExecutor(max_workers=1) as executor:
        result = executor.submit(preview_worker.process_preview, verification)
        try:
            assert opened.wait(timeout=5)
            state = wait_for(lambda: ready_state(service, owner, report_id))
            service.stop_preview(owner, report_id, state["id"])
            assert service.preview_state(owner, report_id)["password"] is None
        finally:
            if (state := service.preview_state(owner, report_id)) and state["id"]:
                service.stop_preview(owner, report_id, state["id"])
        assert result.result(timeout=10)
    assert cleaned.is_set() and verification.status(state["id"]) == "closed"

    service.start_preview(owner, report_id)
    request = verification.claim()
    assert request and verification.ready(request.id, "abandoned-test-password")
    removed = []
    monkeypatch.setattr(preview_worker, "cleanup_managed_preview", removed.append)
    preview_worker.reconcile_previews(verification)
    assert removed == [request.id]
    assert service.preview_state(owner, report_id)["password"] is None


def ready_state(service, code, report_id):
    state = service.preview_state(code, report_id)
    return state if state and state["password"] else None


def wait_for(function):
    deadline = monotonic() + 15
    while monotonic() < deadline:
        if value := function():
            return value
        sleep(0.1)
    pytest.fail("Preview did not reach the expected state.")
