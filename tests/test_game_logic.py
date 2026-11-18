import pytest

from logic_utils import check_guess, get_range_for_difficulty, parse_guess


def test_winning_guess():
    # If the secret is 50 and guess is 50, it should be a win
    result = check_guess(50, 50)
    assert result == "Win"


def test_guess_too_high():
    # If secret is 50 and guess is 60, hint should be "Too High"
    result = check_guess(60, 50)
    assert result == "Too High"


def test_guess_too_low():
    # If secret is 50 and guess is 40, hint should be "Too Low"
    result = check_guess(40, 50)
    assert result == "Too Low"


@pytest.mark.parametrize(
    ("difficulty", "expected"),
    [("Easy", (1, 20)), ("Normal", (1, 100)), ("Hard", (1, 50))],
)
def test_difficulty_range(difficulty, expected):
    assert get_range_for_difficulty(difficulty) == expected


@pytest.mark.parametrize("raw", ["50", " 50 ", "+50"])
def test_integer_input(raw):
    assert parse_guess(raw) == (True, 50, None)


@pytest.mark.parametrize("raw", [None, "", "   ", "nope", "4.5", "nan", "inf"])
def test_invalid_input(raw):
    ok, value, error = parse_guess(raw)
    assert not ok
    assert value is None
    assert error
