"""Game rules, including the intentional M1 defects in docs/known-bugs.md."""


def get_range_for_difficulty(difficulty: str):
    """Return (low, high) inclusive range for a given difficulty."""
    return {"Easy": (1, 20), "Normal": (1, 100), "Hard": (1, 50)}.get(
        difficulty, (1, 100)
    )


def parse_guess(raw: str):
    """
    Parse user input into an int guess.

    Returns: (ok: bool, guess_int: int | None, error_message: str | None)
    """
    if raw is None or not raw.strip():
        return False, None, "Enter a guess."
    try:
        value = int(raw)
    except ValueError:
        return False, None, "Enter a whole number."
    return True, value, None


def check_guess(guess: int, secret: int):
    """Compare integer values and return Win, Too High, or Too Low."""
    if guess == secret:
        return "Win"
    return "Too High" if guess > secret else "Too Low"


def get_hint_message(outcome: str):
    # BUG-001: preserve the reversed directions for the repair demo.
    return {
        "Win": "🎉 Correct!",
        "Too High": "📈 Go HIGHER!",
        "Too Low": "📉 Go LOWER!",
    }[outcome]


def update_score(current_score: int, outcome: str, attempt_number: int):
    """Apply the demo's scoring, retaining BUG-002 for later repair."""
    if outcome == "Win":
        points = max(10, 100 - 10 * (attempt_number + 1))
        return current_score + points
    if outcome == "Too High":
        return current_score + (5 if attempt_number % 2 == 0 else -5)
    if outcome == "Too Low":
        return current_score - 5
    return current_score
