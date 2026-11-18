from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest


APP = str(Path(__file__).resolve().parents[1] / "app.py")


def test_winning_guess_uses_shared_logic(monkeypatch):
    import logic_utils

    calls = []

    def winning_comparison(guess, secret):
        calls.append((guess, secret))
        return "Win"

    monkeypatch.setattr(logic_utils, "check_guess", winning_comparison)
    app = AppTest.from_file(APP, default_timeout=15).run()
    app.text_input[0].set_value("50")
    app.button[0].click().run()
    assert not app.exception
    assert calls
    assert any("You won!" in message.value for message in app.success)


def test_invalid_input_displays_error():
    app = AppTest.from_file(APP, default_timeout=15).run()
    app.text_input[0].set_value("not a number")
    app.button[0].click().run()
    assert not app.exception
    assert any("number" in message.value.lower() for message in app.error)


def test_rerun_preserves_round():
    app = AppTest.from_file(APP, default_timeout=15).run()
    before = dict(app.session_state["game"])
    app.run()
    assert not app.exception
    assert app.session_state["game"] == before


@pytest.mark.parametrize("status", ["won", "lost"])
def test_restart_after_finished_round(status):
    app = AppTest.from_file(APP, default_timeout=15).run()
    app.session_state["game"].update(status=status, history=[10], score=25)
    app.button[1].click().run()
    assert not app.exception
    state = app.session_state["game"]
    assert state["status"] == "playing"
    assert state["history"] == []
    assert state["score"] == 0


def test_difficulty_change_starts_round_in_selected_range():
    app = AppTest.from_file(APP, default_timeout=15).run()
    app.selectbox[0].set_value("Easy").run()
    assert not app.exception
    state = app.session_state["game"]
    assert state["difficulty"] == "Easy"
    assert 1 <= state["secret"] <= 20
    assert "between 1 and 20" in app.info[0].value
    app.button[1].click().run()
    assert not app.exception
    assert 1 <= app.session_state["game"]["secret"] <= 20


def test_hiding_hint_does_not_prevent_win():
    app = AppTest.from_file(APP, default_timeout=15).run()
    app.checkbox[0].set_value(False)
    app.text_input[0].set_value(str(app.session_state["game"]["secret"]))
    app.button[0].click().run()
    assert not app.exception
    assert not app.warning
    assert app.session_state["game"]["status"] == "won"
