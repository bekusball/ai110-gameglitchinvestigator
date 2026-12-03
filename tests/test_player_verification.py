from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from threading import Event

import pytest

from repair import preview_worker, reporting
from repair.developer import DeveloperReportService, InvalidDeveloperKeyError, ReviewError, initialize_developer_key
from repair.jobs import RepairQueue
from repair.previews import PREVIEW_URL, PreviewSession, load_validated_artifact
from repair.verification import VerificationError, VerificationStore
from repair_test_support import RUN_ID, player_reports, ready_state, records, snapshot, verified_records, wait_for

DIGEST = "b" * 64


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


def test_worker_wipes_credentials_and_reconciles_only_recorded_preview(player_reports, monkeypatch):
    store, service, owner = player_reports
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


def test_preview_expiry_revokes_credentials_and_releases_the_slot(player_reports, monkeypatch):
    store, service, owner = player_reports
    first = submit(service, owner)
    validate_next(store)
    second = submit(service, owner, submission_id="second")
    validate_next(store)
    now = 1000.0
    verification = VerificationStore(store, clock=lambda: now)
    monkeypatch.setattr(reporting, "VerificationStore", lambda _: verification)
    monkeypatch.setattr(preview_worker, "time", lambda: now)
    service.start_preview(owner, first)
    closed = []

    def advance(_seconds):
        nonlocal now
        state = service.preview_state(owner, first)
        assert state["password"] == "expiring-password"
        now = state["expires_at"]
        assert service.preview_state(owner, first)["password"] is None

    @contextmanager
    def preview(_run_id, *, session_id, **_kwargs):
        try:
            yield PreviewSession(PREVIEW_URL, "preview", "expiring-password")
        finally:
            state = service.preview_state(owner, first)
            assert state["status"] == "stopping" and state["password"] is None
            closed.append(session_id)

    monkeypatch.setattr(preview_worker, "sleep", advance)
    monkeypatch.setattr(preview_worker, "open_candidate_preview", preview)
    assert preview_worker.process_preview(verification)
    state = service.preview_state(owner, first)
    assert state["status"] == "expired" and state["password"] is None
    assert closed == [state["id"]]
    service.start_preview(owner, second)
    request = verification.claim()
    assert request is not None and request.id == service.preview_state(owner, second)["id"]
    assert request.id != state["id"] and verification.ready(request.id, "next-password")


@pytest.mark.parametrize("during", ["startup", "ready"])
def test_preview_worker_stops_and_cleans_up_on_shutdown(player_reports, monkeypatch, during):
    store, service, owner = player_reports
    report_id = submit(service, owner)
    validate_next(store)
    service.start_preview(owner, report_id)
    verification = VerificationStore(store)
    stop, started, cleaned = Event(), Event(), Event()

    @contextmanager
    def preview(_run_id, *, checkpoint, **_kwargs):
        started.set()
        try:
            if during == "startup":
                assert stop.wait(5)
                checkpoint()
            yield PreviewSession(PREVIEW_URL, "preview", "shutdown-fixture-password")
        finally:
            assert service.preview_state(owner, report_id)["password"] is None
            cleaned.set()

    monkeypatch.setattr(preview_worker, "open_candidate_preview", preview)
    with ThreadPoolExecutor(max_workers=1) as executor:
        result = executor.submit(preview_worker.process_preview, verification, stop=stop)
        try:
            assert started.wait(5)
            if during == "ready":
                assert wait_for(lambda: ready_state(service, owner, report_id))
            stop.set()
            assert result.result(timeout=5)
        finally:
            stop.set()
            state = service.preview_state(owner, report_id)
            service.stop_preview(owner, report_id, state["id"])
    state = service.preview_state(owner, report_id)
    assert cleaned.is_set() and state["status"] == "closed" and state["password"] is None
    if during == "startup":
        assert state["ready_at"] is None


def test_developer_preview_is_private_and_respects_the_shared_slot(player_reports, verified_records):
    store, service, owner = player_reports
    report_id = submit(service, owner)
    artifact = load_validated_artifact(RUN_ID, local_root=verified_records)
    queue = RepairQueue(store)
    claim = queue.claim_next()
    assert claim and queue.dispatch(claim)
    assert queue.finish(claim, "validated", investigation_id=RUN_ID, candidate_digest=artifact.digest)

    credential_path = verified_records / "developer-key.json"
    key = initialize_developer_key(credential_path)
    inbox = DeveloperReportService(store.path, credential_path=credential_path, local_root=verified_records)
    with pytest.raises(InvalidDeveloperKeyError):
        inbox.start_preview(owner, report_id, expected_digest=artifact.digest)
    with pytest.raises(ReviewError, match="changed"):
        inbox.start_preview(key, report_id, expected_digest="f" * 64)

    previews = VerificationStore(store)
    service.start_preview(owner, report_id)
    player_request = previews.claim()
    assert player_request and previews.ready(player_request.id, "player-password")
    assert inbox.preview_state(key, report_id) is None
    with pytest.raises(VerificationError, match="already in use"):
        inbox.start_preview(key, report_id, expected_digest=artifact.digest)
    inbox.stop_preview(key, report_id, player_request.id)
    assert service.preview_state(owner, report_id)["password"] == "player-password"
    service.stop_preview(owner, report_id, player_request.id)
    previews.finish(player_request.id, "closed")

    inbox.start_preview(key, report_id, expected_digest=artifact.digest)
    inbox.start_preview(key, report_id, expected_digest=artifact.digest)
    request = previews.claim()
    assert request and request.candidate_digest == artifact.digest and request.id != player_request.id
    assert previews.ready(request.id, "developer-password")
    assert inbox.preview_state(key, report_id)["password"] == "developer-password"
    with pytest.raises(InvalidDeveloperKeyError):
        inbox.preview_state(owner, report_id)
    assert service.preview_state(owner, report_id)["password"] is None
    assert service.preview_state(owner, report_id)["id"] == player_request.id
    with pytest.raises(VerificationError, match="Open this report"):
        service.save_feedback(owner, report_id, request.id, "resolved")
    service.stop_preview(owner, report_id, request.id)
    assert previews.status(request.id) == "ready"
    with pytest.raises(InvalidDeveloperKeyError):
        inbox.stop_preview(owner, report_id, request.id)
    inbox.stop_preview(key, report_id, request.id)
    assert previews.status(request.id) == "stopping"
    assert inbox.preview_state(key, report_id)["password"] is None
