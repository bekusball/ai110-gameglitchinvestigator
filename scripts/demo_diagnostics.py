"""Manual checkpoint: python -m scripts.demo_diagnostics (no data is saved)."""

from copy import deepcopy
import json

from game_state import ATTEMPT_LIMITS, new_round, submit_guess
from repair.diagnostics import capture_game_state, capture_snapshot, record_guess


def main():
    state = new_round(randint=lambda low, high: 50)
    # Deliberately supply unrelated fields to demonstrate the allowlist.
    state["recovery_code"] = "DO_NOT_CAPTURE"
    state["credentials"] = {"password": "DO_NOT_CAPTURE"}
    events = []
    while state["status"] == "playing":
        before = capture_game_state(state)
        outcome, message = submit_guess(state, "90")
        events = record_guess(
            events, before, state, outcome=outcome, displayed_hint=message,
            displayed_attempts_left=ATTEMPT_LIMITS["Normal"] - before["attempts"],
            displayed_score=before["score"],
        )
    events[-1]["raw_input"] = "DO_NOT_CAPTURE"
    snapshot = capture_snapshot(state, events)
    original = deepcopy(snapshot)

    # Change the live inputs after capture; the frozen snapshot must not follow.
    state["history"].append(12)
    state["score"] = 999
    events[-1]["after"]["score"] = 999

    print(json.dumps(snapshot, indent=2))
    print("\nManual checkpoint summary")
    print(f"Captured guesses: {len(snapshot['game']['history'])}")
    print(f"First resulting score: {snapshot['events'][0]['after']['score']}")
    print(f"Final status: {snapshot['game']['status']}")
    print(f"Final displayed attempts left: {snapshot['events'][-1]['displayed']['attempts_left']}")
    print(f"Private fields excluded: {'DO_NOT_CAPTURE' not in json.dumps(snapshot)}")
    print(f"Snapshot unchanged after input mutations: {snapshot == original}")
    print("No report, file, or database was saved.")


if __name__ == "__main__":
    main()
