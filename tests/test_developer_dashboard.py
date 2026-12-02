import pytest

from repair.developer import DeveloperReportService, InvalidDeveloperKeyError, initialize_developer_key
from repair.jobs import RepairQueue
from repair.previews import load_validated_artifact
from repair_test_support import RUN_ID, click, find, player_reports, records, snapshot, start_game, verified_records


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
