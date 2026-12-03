from concurrent.futures import CancelledError
from threading import Event

import pytest

from repair.developer import DeveloperReportService, InvalidDeveloperKeyError, initialize_developer_key
from repair.jobs import RepairQueue
from repair.previews import load_validated_artifact
from repair.verification import VerificationStore
from repair_test_support import (
    RUN_ID, click, find, player_reports, records, snapshot, start_game, verified_records, wait_for_report_details,
)


@pytest.fixture
def dashboard_data(player_reports, verified_records):
    store, reports, owner = player_reports
    first = reports.submit_report(
        owner, submission_id="first", description="Validated hint report", snapshot=snapshot(),
    )["id"]
    second = reports.submit_report(
        owner, submission_id="second", description="Still queued", snapshot=snapshot(),
    )["id"]
    queue = RepairQueue(store)
    claim = queue.claim_next()
    assert claim and claim.report_id == first and queue.dispatch(claim)
    digest = load_validated_artifact(RUN_ID, local_root=verified_records).digest
    assert queue.finish(claim, "validated", investigation_id=RUN_ID, candidate_digest=digest)
    key_path = verified_records / "developer-key.json"
    key = initialize_developer_key(key_path)
    service = DeveloperReportService(store.path, credential_path=key_path, local_root=verified_records)
    return service, key, owner, first, second


def test_dashboard_lists_newest_reports_with_validated_filter(dashboard_data):
    service, key, owner, first, second = dashboard_data
    with pytest.raises(InvalidDeveloperKeyError):
        service.list_dashboard_reports(owner)
    assert [row["id"] for row in service.list_dashboard_reports(key)] == [first]
    assert [row["id"] for row in service.list_dashboard_reports(key, validated_only=False)] == [second, first]
    service.record_decision(key, first, "rejected")
    [row] = service.list_dashboard_reports(key)
    assert row["decision"] == "rejected"
    [attempt] = service.dashboard_attempts(key, first)
    assert attempt["investigation_id"] == RUN_ID


def test_settings_switch_locks_dashboard_and_preserves_the_round(dashboard_data, monkeypatch):
    service, key, owner, _, _ = dashboard_data
    game = start_game()
    find(game.sidebar.toggle, "Developer dashboard").set_value(True).run()
    from repair import dashboard

    monkeypatch.setattr(dashboard, "DeveloperReportService", lambda: service)
    game.run()
    assert not game.exception and not game.dataframe
    original = dict(game.session_state.game)
    find(game.text_input, "Developer key").set_value(owner)
    click(game, "Unlock dashboard")
    assert any("invalid" in message.value.lower() for message in game.error)
    assert not game.dataframe
    find(game.text_input, "Developer key").set_value(key)
    click(game, "Unlock dashboard")
    assert game.dataframe[0].value["Report"].tolist() == ["Validated hint report"]
    find(game.checkbox, "Validated only").uncheck().run()
    assert game.dataframe[0].value["Report"].tolist() == ["Still queued", "Validated hint report"]
    click(game, "Close dashboard")
    assert not game.dataframe and game.session_state.game == original
    find(game.sidebar.toggle, "Developer dashboard").set_value(True).run()
    assert not game.dataframe
    find(game.text_input, "Developer key")


@pytest.mark.parametrize("action", ["switch", "clear", "close"])
def test_dashboard_cancels_the_inflight_read(dashboard_data, monkeypatch, action):
    from repair import dashboard

    service, key, _, first, second = dashboard_data
    original = service.get_report
    started, interrupted, cleanup = Event(), Event(), Event()

    def read_report(key, report_id, *, checkpoint):
        if report_id != first:
            return original(key, report_id, checkpoint=checkpoint)
        started.set()
        try:
            while not cleanup.wait(0.02):
                checkpoint()
        except CancelledError:
            interrupted.set()
            raise

    monkeypatch.setattr(dashboard, "DeveloperReportService", lambda: service)
    monkeypatch.setattr(service, "get_report", read_report)
    game = start_game()
    find(game.sidebar.toggle, "Developer dashboard").set_value(True).run()
    find(game.text_input, "Developer key").set_value(key)
    click(game, "Unlock dashboard")
    find(game.checkbox, "Validated only").uncheck().run()
    try:
        find(game.selectbox, "Report").select(first).run()
        assert started.wait(5)
        assert any(message.value == "Loading report details…" for message in game.info)
        assert not any(caption.value == f"Report {first}" for caption in game.caption)

        if action == "switch":
            find(game.selectbox, "Report").select(second).run()
        elif action == "clear":
            find(game.selectbox, "Report").set_value(None).run()
        else:
            click(game, "Close dashboard")
        assert interrupted.wait(5)
        if action == "switch":
            wait_for_report_details(game)
            assert any(caption.value == f"Report {second}" for caption in game.caption)
        else:
            assert not any(message.value == "Loading report details…" for message in game.info)
            assert {"Approve", "Reject", "Start review preview"}.isdisjoint(button.label for button in game.button)
        assert not any(caption.value == f"Report {first}" for caption in game.caption)
    finally:
        cleanup.set()


@pytest.mark.parametrize(("button", "decision"), [("Approve", "Approved"), ("Reject", "Rejected")])
def test_dashboard_previews_and_decides_before_player_feedback(
    dashboard_data, player_reports, monkeypatch, button, decision,
):
    from repair import dashboard

    service, key, _, report_id, _ = dashboard_data
    monkeypatch.setattr(dashboard, "DeveloperReportService", lambda: service)
    game = start_game(timeout=60)
    find(game.sidebar.toggle, "Developer dashboard").set_value(True).run()
    find(game.text_input, "Developer key").set_value(key)
    click(game, "Unlock dashboard")
    find(game.selectbox, "Report").select(report_id).run()
    wait_for_report_details(game)
    assert any("Go HIGHER!" in diff.value for diff in game.code)
    checks = next(table.value["Check"] for table in game.dataframe if "Check" in table.value)
    assert "baseline.regression" in checks.tolist()

    click(game, "Start review preview")
    store, _, _ = player_reports
    verification = VerificationStore(store)
    request = verification.claim()
    assert request is not None and verification.ready(request.id, "review-only-password")
    click(game, "Refresh dashboard")
    wait_for_report_details(game)
    assert find(game.get("link_button"), "Open review preview")
    assert any(code.value == "review-only-password" for code in game.code)

    click(game, button)
    wait_for_report_details(game)
    assert game.dataframe[0].value["Decision"].tolist() == [decision]
    assert find(game.button, "Approve").disabled and find(game.button, "Reject").disabled
    assert service.get_report(key, report_id)["candidate"]["feedback"] is None
    assert service.preview_state(key, report_id)["password"] == "review-only-password"
    click(game, "Stop review preview")
    assert service.preview_state(key, report_id)["password"] is None


def test_dashboard_mutes_rejected_and_nonvalidated_rows():
    from repair.dashboard import _row_style

    assert not any(_row_style({"Investigation": "Validated", "Decision": "Approved"}))
    assert all(_row_style({"Investigation": "Validated", "Decision": "Rejected"}))
    assert all(_row_style({"Investigation": "Queued", "Decision": ""}))
