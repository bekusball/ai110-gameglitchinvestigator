from contextlib import closing
from copy import deepcopy
import json
from pathlib import Path
import sqlite3
from unittest.mock import patch

import pytest
from streamlit.testing.v1 import AppTest

from repair import storage
from repair.jobs import RepairQueue
from repair.worker import process_one


APP = str(Path(__file__).resolve().parents[1] / "app.py")


@pytest.fixture
def database(tmp_path, monkeypatch):
    path = tmp_path / "reports.sqlite3"
    monkeypatch.setattr(storage, "DEFAULT_DB_PATH", path)
    return path


def start_game():
    with patch("random.randint", return_value=50):
        app = AppTest.from_file(APP, default_timeout=15).run()
    assert not app.exception
    return app


def find(elements, label):
    element = next((item for item in elements if item.label == label), None)
    assert element is not None, f"Expected the {label!r} control"
    return element


def click(app, label):
    find(app.button, label).click().run()
    assert not app.exception


def guess(app, value):
    find(app.text_input, "Enter your guess:").set_value(str(value))
    click(app, "Submit Guess 🚀")


def describe(app, text, expected=""):
    find(app.text_area, "What went wrong?").set_value(text)
    find(app.text_area, "What did you expect?").set_value(expected)


def recover(app, code):
    field = find(app.text_input, "Recovery code")
    field.set_value(code)
    click(app, "Restore report history")

  
def saved_reports(database):
    assert database.is_file()
    with closing(sqlite3.connect(database)) as db:
        db.row_factory = sqlite3.Row
        return [dict(row) for row in db.execute("SELECT * FROM reports")]


def test_reporting_is_available_and_does_not_initialize_database_until_used(database):
    app = start_game()
    assert not database.exists()
    find(app.button, "Report a bug")
    assert any(item.value == "My reports" for item in app.subheader)


def test_opening_form_freezes_game_and_events_even_if_play_continues(database):
    app = start_game()
    guess(app, 90)
    before = deepcopy(app.session_state["game"])
    captured_events = deepcopy(app.session_state["diagnostic_events"])
    click(app, "Report a bug")
    assert app.session_state["game"] == before
    guess(app, 40)
    later = deepcopy(app.session_state["game"])
    describe(app, "Hint was reversed.", "Tell me to guess lower.")
    click(app, "Submit report")
    assert app.session_state["game"] == later
    [report] = saved_reports(database)
    packet = json.loads(report["snapshot_json"])
    assert packet["game"]["history"] == [90]
    assert packet["events"] == captured_events
    assert report["description"] == "Hint was reversed."
    assert report["expected_behavior"] == "Tell me to guess lower."
    assert report["ai_notice_version"] == storage.AI_NOTICE_VERSION
    assert any("Received" in item.value and report["id"] in item.value for item in app.success)
    assert any(item.label.startswith("Queued") for item in app.expander)
    find(app.button, "Refresh reports")


@pytest.mark.parametrize("result", ["won", "lost"])
def test_terminal_round_can_be_reported(database, result):
    app = start_game()
    for _ in range(8):
        guess(app, 50 if result == "won" else 90)
        if app.session_state["game"]["status"] == result:
            break
    assert app.session_state["game"]["status"] == result
    click(app, "Report a bug")
    describe(app, "The final result looks wrong.")
    click(app, "Submit report")
    [report] = saved_reports(database)
    assert json.loads(report["snapshot_json"])["game"]["status"] == result


@pytest.mark.parametrize(("description", "expected"), [
    ("   ", ""), ("x" * 2001, ""), ("A problem", "y" * 1001),
])
def test_invalid_text_keeps_the_draft_and_creates_no_report(database, description, expected):
    app = start_game()
    click(app, "Report a bug")
    before = deepcopy(app.session_state["report_draft"])
    describe(app, description, expected)
    click(app, "Submit report")
    assert any("report" in item.value.lower() for item in app.error)
    assert find(app.text_area, "What went wrong?").value == description
    assert find(app.text_area, "What did you expect?").value == expected
    assert app.session_state["report_draft"] == before
    assert saved_reports(database) == []


def test_retry_after_storage_error_keeps_same_request_and_creates_one_report(database, monkeypatch):
    app = start_game()
    guess(app, 90)
    click(app, "Report a bug")
    draft = deepcopy(app.session_state["report_draft"])
    describe(app, "The wrong hint appeared.")
    save = storage.ReportStore.submit_report

    def save_then_lose_response(self, **fields):
        save(self, **fields)
        raise storage.StorageError("PRIVATE backend error")

    with monkeypatch.context() as scoped:
        scoped.setattr(storage.ReportStore, "submit_report", save_then_lose_response)
        click(app, "Submit report")
    assert any("try again" in item.value.lower() for item in app.error)
    assert all("PRIVATE" not in item.value for item in app.error)
    assert app.session_state["report_draft"] == draft
    assert find(app.text_area, "What went wrong?").value == "The wrong hint appeared."
    [original] = saved_reports(database)
    click(app, "Submit report")
    app.run()
    assert saved_reports(database) == [original]


def test_opening_during_storage_error_keeps_the_snapshot_for_retry(database, monkeypatch):
    app = start_game()
    guess(app, 90)

    def unavailable(self, *args, **kwargs):
        raise storage.StorageError("PRIVATE backend error")

    with monkeypatch.context() as scoped:
        scoped.setattr(storage.ReportStore, "__init__", unavailable)
        click(app, "Report a bug")
    assert any("try again" in item.value.lower() for item in app.error)
    draft = deepcopy(app.session_state["report_draft"])
    guess(app, 40)
    assert app.session_state["report_draft"] == draft
    if any(item.label == "Retry report setup" for item in app.button):
        click(app, "Retry report setup")
    describe(app, "It said to go higher.")
    click(app, "Submit report")
    [report] = saved_reports(database)
    assert report["submission_id"] == draft["submission_id"]


def test_fresh_session_recovers_its_own_history_without_showing_diagnostics(database):
    first = start_game()
    click(first, "Report a bug")
    code = next(item.value for item in first.code if item.value.startswith("ggi_"))
    describe(first, "I saw a reversed hint.", "Point toward the secret.")
    click(first, "Submit report")

    second = start_game()
    click(second, "Report a bug")
    describe(second, "My score increased unexpectedly.")
    click(second, "Submit report")
    assert all(item.value != "I saw a reversed hint." for item in second.text)
    recover(second, "invalid")
    assert any("invalid" in item.value.lower() for item in second.error)
    assert any(item.value == "My score increased unexpectedly." for item in second.text)

    reopened = start_game()
    recover(reopened, f"  {code}\n")
    shown = [item.value for item in reopened.text]
    assert "I saw a reversed hint." in shown
    assert "Point toward the secret." in shown
    assert "My score increased unexpectedly." not in shown
    assert not any("snapshot" in value for value in shown)
    assert not reopened.code
    assert not reopened.error

    click(reopened, "Report a bug")
    assert not reopened.code
    describe(reopened, "A second bug in the same history.")
    click(reopened, "Submit report")
    reports = saved_reports(database)
    assert len(reports) == 3
    assert len({row["owner_id"] for row in reports if row["description"] != "My score increased unexpectedly."}) == 1


def test_refresh_reports_shows_worker_outcome_without_changing_round(database):
    app = start_game()
    with patch("logic_utils.get_hint_message", return_value="📈 Go HIGHER!"):
        guess(app, 90)
    click(app, "Report a bug")
    describe(app, "The hint was backwards.")
    click(app, "Submit report")
    assert any(item.label.startswith("Queued") for item in app.expander)
    round_before = deepcopy(app.session_state["game"])

    assert process_one(RepairQueue(storage.ReportStore(database)))
    click(app, "Refresh reports")
    assert any(item.label.startswith("Simulation complete") for item in app.expander)
    assert any("No fix was generated" in item.value for item in app.caption)
    assert app.session_state["game"] == round_before

    another_player = start_game()
    click(another_player, "Report a bug")
    describe(another_player, "A problem without hint evidence.")
    click(another_player, "Submit report")
    assert process_one(RepairQueue(storage.ReportStore(database)))
    click(another_player, "Refresh reports")
    assert any(item.label.startswith("Unsupported") for item in another_player.expander)
    assert not any(item.label.startswith("Simulation complete") for item in another_player.expander)
    assert all(item.value != "The hint was backwards." for item in another_player.text)
