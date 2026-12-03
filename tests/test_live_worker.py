from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, nullcontext
from threading import Event

import pytest

from repair import ai_provider, preview_worker
from repair.jobs import RepairQueue
from repair.previews import PREVIEW_URL, PreviewSession
from repair.storage import StorageError
from repair.verification import VerificationStore
from repair_test_support import player_reports, ready_state, snapshot, wait_for
from scripts import repair_worker


@pytest.mark.parametrize("first", ["preview", "investigation"])
def test_live_worker_runs_investigations_and_previews_independently(player_reports, monkeypatch, first):
    store, service, owner = player_reports
    report_id = service.submit_report(owner, submission_id="first", description="Fixture repair", snapshot=snapshot())["id"]
    queue = RepairQueue(store)
    claim = queue.claim_next()
    assert claim is not None and queue.dispatch(claim)
    assert queue.finish(claim, "validated", investigation_id=claim.token, candidate_digest="b" * 64)
    verification = VerificationStore(store)
    stop = Event()
    allow_investigation, investigating, finished, closed = Event(), Event(), Event(), Event()

    @contextmanager
    def preview(_run_id, **_kwargs):
        try:
            yield PreviewSession(PREVIEW_URL, "preview", "concurrency-fixture-password")
        finally:
            closed.set()

    def investigate(_queue, **_kwargs):
        if finished.is_set():
            return False
        assert allow_investigation.wait(10)
        investigating.set()
        assert wait_for(lambda: ready_state(service, owner, report_id))
        finished.set()
        return True

    monkeypatch.setattr(preview_worker, "open_candidate_preview", preview)
    monkeypatch.setattr(repair_worker, "process_one", investigate)
    monkeypatch.setattr(repair_worker, "_POLL_SECONDS", 0.05)
    if first == "preview":
        service.start_preview(owner, report_id)
    else:
        allow_investigation.set()

    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(repair_worker._run_live_worker, queue, verification, lambda: None, stop=stop)
        try:
            if first == "preview":
                assert wait_for(lambda: ready_state(service, owner, report_id))
                allow_investigation.set()
            else:
                assert investigating.wait(5)
                service.start_preview(owner, report_id)
            assert finished.wait(5)
            assert ready_state(service, owner, report_id) and not closed.is_set()
        finally:
            allow_investigation.set()
            stop.set()
        future.result(timeout=10)

    state = service.preview_state(owner, report_id)
    assert closed.is_set() and state["status"] == "closed" and state["password"] is None


def test_live_worker_surfaces_preview_loop_failure(player_reports, monkeypatch):
    store, _, _ = player_reports

    def broken(*_args, **_kwargs):
        raise RuntimeError("Fixture preview loop failure")

    monkeypatch.setattr(repair_worker, "run_preview_loop", broken, raising=False)
    monkeypatch.setattr(repair_worker, "process_one", lambda *a, **k: False)
    stop = Event()
    with pytest.raises(StorageError, match="Preview worker stopped unexpectedly"):
        repair_worker._run_live_worker(RepairQueue(store), VerificationStore(store), lambda: None, stop=stop)
    assert stop.is_set()


@pytest.mark.parametrize("key", [None, "my-dev-key", "sk-proj-abc", "sk-" + "x" * 24 + ".", "Bearer sk-" + "x" * 24])
def test_cli_live_exits_before_polling_with_invalid_openai_key(tmp_path, monkeypatch, capsys, key):
    database = tmp_path / "reports.sqlite3"
    if key is None:
        monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    else:
        monkeypatch.setenv("OPENAI_API_KEY", key)
    monkeypatch.setattr(ai_provider, "HTTPSConnection", lambda *a, **k: pytest.fail("Format check used HTTPS"))
    monkeypatch.setattr(repair_worker, "worker_lock", lambda: pytest.fail("Worker started before key check"))

    assert repair_worker.main(["--live", "--database", str(database)]) == 1
    output = capsys.readouterr()
    assert not output.out
    assert not database.exists()
    if key is None:
        assert "Set OPENAI_API_KEY" in output.err
    else:
        assert "OPENAI_API_KEY has an invalid format" in output.err
        assert key not in output.err


@pytest.mark.parametrize(("args", "code"), [([], 130), (["--once"], 0), (["--live", "--once"], 0)])
def test_cli_keeps_preview_loop_out_of_simulation_and_once(player_reports, monkeypatch, args, code):
    store, _, _ = player_reports
    calls = []

    class FakeProvider:
        def check_configuration(self):
            pass

    def investigate(_queue, *, provider_factory, **_kwargs):
        calls.append(provider_factory is not None)
        if "--once" not in args:
            raise KeyboardInterrupt
        return False

    monkeypatch.setattr(repair_worker, "worker_lock", nullcontext)
    monkeypatch.setattr(repair_worker, "OpenAIGameProvider", lambda _: FakeProvider())
    monkeypatch.setattr(repair_worker, "process_one", investigate)
    monkeypatch.setattr(repair_worker, "run_preview_loop", lambda *a, **k: pytest.fail("Preview loop must stay off"))
    assert repair_worker.main(["--database", str(store.path), *args]) == code
    assert calls == ["--live" in args]


def test_cli_live_interrupt_joins_preview_before_releasing_worker_lock(player_reports, monkeypatch):
    store, _, _ = player_reports
    started, closed = Event(), Event()

    class FakeProvider:
        def check_configuration(self):
            pass

    @contextmanager
    def lock():
        yield
        assert closed.is_set()

    def preview_loop(_verification, stop, **_kwargs):
        started.set()
        assert stop.wait(5)
        closed.set()

    def investigate(_queue, **_kwargs):
        assert started.wait(5)
        raise KeyboardInterrupt

    monkeypatch.setattr(repair_worker, "OpenAIGameProvider", lambda _: FakeProvider())
    monkeypatch.setattr(repair_worker, "worker_lock", lock)
    monkeypatch.setattr(repair_worker, "run_preview_loop", preview_loop)
    monkeypatch.setattr(repair_worker, "process_one", investigate)
    assert repair_worker.main(["--database", str(store.path), "--live"]) == 130
    assert closed.is_set()
