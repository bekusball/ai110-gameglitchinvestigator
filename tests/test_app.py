from pathlib import Path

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
