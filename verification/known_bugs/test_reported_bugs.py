"""Correct-behavior checks: intentionally fail on the M1 demo, never xfail.

Run explicitly: python -m pytest verification/known_bugs -q
These exercise the playable app so both the original and refactored demo
can be checked without depending on the representation of game state.
"""

from pathlib import Path
from unittest.mock import patch

import pytest
from streamlit.testing.v1 import AppTest


APP = str(Path(__file__).resolve().parents[2] / "app.py")


def start_game(secret):
    with patch("random.randint", return_value=secret):
        app = AppTest.from_file(APP, default_timeout=15).run()
    assert not app.exception
    return app


def guess(app, value):
    app.text_input[0].set_value(str(value))
    app.button[0].click().run()
    assert not app.exception


def displayed_score(app):
    # The debug panel is rendered before submission; refresh to read its state.
    app.run()
    return next(
        int(item.value.split(":", 1)[1].strip().strip("`"))
        for item in app.markdown
        if item.value.startswith("Score:")
    )


@pytest.mark.parametrize(
    ("secret", "value", "direction"), [(91, 90, "HIGHER"), (50, 90, "LOWER")]
)
def test_bug_001_hint_points_toward_secret(secret, value, direction):
    app = start_game(secret)
    guess(app, value)
    assert direction in app.warning[0].value


def test_bug_002_wrong_high_guess_costs_five_points():
    app = start_game(50)
    guess(app, 90)
    assert displayed_score(app) == -5


def test_bug_002_six_wrong_high_guesses_cost_thirty_points():
    app = start_game(50)
    for _ in range(6):
        guess(app, 90)
    assert displayed_score(app) == -30


def test_bug_002_first_guess_win_awards_ninety_points():
    app = start_game(50)
    guess(app, 50)
    assert displayed_score(app) == 90


def test_bug_003_normal_allows_eight_real_guesses():
    app = start_game(50)
    for _ in range(7):
        guess(app, 90)
    assert not any("Out of attempts" in item.value for item in app.error)
    guess(app, 90)
    assert any("Out of attempts" in item.value for item in app.error)


def test_bug_003_banner_agrees_with_game_over():
    app = start_game(50)
    for _ in range(8):
        guess(app, 90)
        if any("Out of attempts" in item.value for item in app.error):
            assert "Attempts left: 0" in app.info[0].value
            return
    pytest.fail("The game did not end within eight wrong guesses")
