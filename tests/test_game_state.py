from copy import deepcopy

import pytest

from game_state import new_round, submit_guess


@pytest.mark.parametrize(
    ("difficulty", "bounds"),
    [("Easy", (1, 20)), ("Normal", (1, 100)), ("Hard", (1, 50))],
)
def test_new_round_uses_selected_range(difficulty, bounds):
    calls = []

    def choose_secret(low, high):
        calls.append((low, high))
        return high

    state = new_round(difficulty, randint=choose_secret)
    assert calls == [bounds]
    assert state["secret"] == bounds[1]
    assert state["difficulty"] == difficulty
    assert state["status"] == "playing"
    assert state["score"] == 0
    assert state["history"] == []


@pytest.mark.parametrize("raw", ["", "nope", "4.5", "0", "101"])
def test_invalid_guess_leaves_round_unchanged(raw):
    state = new_round(randint=lambda low, high: 50)
    before = deepcopy(state)
    outcome, error = submit_guess(state, raw)
    assert outcome is None
    assert error
    assert state == before


def test_valid_guess_records_integer_and_preserves_secret():
    state = new_round(randint=lambda low, high: 91)
    before_attempts = state["attempts"]
    outcome, message = submit_guess(state, "9")
    assert outcome == "Too Low"
    assert message
    assert state["history"] == [9]
    assert state["secret"] == 91
    assert state["attempts"] == before_attempts + 1
    assert state["status"] == "playing"


def test_correct_guess_wins_and_finished_round_is_unchanged():
    state = new_round(randint=lambda low, high: 50)
    outcome, _ = submit_guess(state, "50")
    assert outcome == "Win"
    assert state["status"] == "won"
    before = deepcopy(state)
    outcome, error = submit_guess(state, "60")
    assert outcome is None
    assert error
    assert state == before


def test_rounds_do_not_share_history():
    first = new_round(randint=lambda low, high: 50)
    second = new_round(randint=lambda low, high: 50)
    submit_guess(first, "40")
    assert second["history"] == []
