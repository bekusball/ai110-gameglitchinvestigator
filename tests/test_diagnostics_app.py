from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

import pytest
from streamlit.testing.v1 import AppTest


APP = str(Path(__file__).resolve().parents[1] / "app.py")


def start_game():
    with patch("random.randint", return_value=50):
        app = AppTest.from_file(APP, default_timeout=15).run()
    assert not app.exception
    return app


def submit(app, value):
    app.text_input[0].set_value(value)
    app.button[0].click().run()
    assert not app.exception


def events_for(app):
    # The empty fallback makes absent instrumentation fail a behavior assertion.
    return app.session_state.filtered_state.get("diagnostic_events", [])


def test_app_keeps_actual_last_event_across_unrelated_reruns():
    app = start_game()
    displayed_score = app.session_state["game"]["score"]
    submit(app, "90")
    events = deepcopy(events_for(app))
    assert len(events) == 1
    assert events[0]["displayed"]["score"] == displayed_score
    assert events[0]["after"]["score"] == app.session_state["game"]["score"]
    assert app.warning[0].value in events[0]["displayed_hint"]
    app.checkbox[0].set_value(False).run()
    assert events_for(app) == events


def test_app_retains_final_banner_and_game_over_event():
    app = start_game()
    for _ in range(8):
        submit(app, "90")
        if app.session_state["game"]["status"] == "lost":
            break
    events = deepcopy(events_for(app))
    assert len(events) == len(app.session_state["game"]["history"])
    assert events[-1]["displayed"]["attempts_left"] == int(app.info[0].value.rsplit(":", 1)[1])
    assert events[-1]["after"]["status"] == "lost"
    app.run()
    assert events_for(app) == events


@pytest.mark.parametrize(("value", "reason"), [
    ("", "empty"), ("PRIVATE", "not_integer"), ("101", "out_of_range"),
])
def test_app_records_rejected_input_category(value, reason):
    app = start_game()
    submit(app, value)
    events = events_for(app)
    assert len(events) == 1
    assert events[0]["rejection"] == reason
    assert "PRIVATE" not in str(events)


@pytest.mark.parametrize("action", ["restart", "difficulty"])
def test_new_round_clears_previous_round_events(action):
    app = start_game()
    submit(app, "90")
    assert len(events_for(app)) == 1
    if action == "restart":
        app.button[1].click().run()
    else:
        app.selectbox[0].set_value("Easy").run()
    assert not app.exception
    assert events_for(app) == []


def test_app_respects_hidden_hints():
    app = start_game()
    app.checkbox[0].set_value(False)
    submit(app, "90")
    events = events_for(app)
    assert len(events) == 1
    assert events[0]["displayed_hint"] is None
