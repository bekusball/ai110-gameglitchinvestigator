"""Round transitions independent of Streamlit."""

import random

import logic_utils


ATTEMPT_LIMITS = {"Easy": 6, "Normal": 8, "Hard": 5}


def new_round(difficulty="Normal", randint=None):
    """Create an independent round; tests may inject the secret generator."""
    low, high = logic_utils.get_range_for_difficulty(difficulty)
    choose_secret = random.randint if randint is None else randint
    return {
        "difficulty": difficulty,
        "secret": choose_secret(low, high),
        # BUG-003: intentionally starts at one, so Normal ends after 7 guesses.
        "attempts": 1,
        "score": 0,
        "status": "playing",
        "history": [],
    }


def submit_guess(state, raw):
    """Update a round in place and return (outcome, message).

    An outcome of None indicates rejected input; the state is unchanged.
    """
    if state["status"] != "playing":
        return None, "This round is over. Start a new game to play again."

    ok, guess, error = logic_utils.parse_guess(raw)
    if not ok:
        return None, error
    low, high = logic_utils.get_range_for_difficulty(state["difficulty"])
    if not low <= guess <= high:
        return None, f"Enter a number between {low} and {high}."

    state["attempts"] += 1
    state["history"].append(guess)
    outcome = logic_utils.check_guess(guess, state["secret"])
    state["score"] = logic_utils.update_score(
        state["score"], outcome, state["attempts"]
    )
    if outcome == "Win":
        state["status"] = "won"
    elif state["attempts"] >= ATTEMPT_LIMITS[state["difficulty"]]:
        state["status"] = "lost"
    return outcome, logic_utils.get_hint_message(outcome)
