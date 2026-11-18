from copy import deepcopy
import json
import subprocess

import pytest

from repair import diagnostics


SOURCE = {"revision": "a" * 40, "digest": "b" * 64}


def round_state():
    # Fixed incident data: future game repairs must not invalidate these tests.
    return {
        "difficulty": "Normal", "secret": 50, "attempts": 1,
        "score": 0, "status": "playing", "history": [],
    }


def recorded_guess(state, events, raw="90", show_hint=True, rejection=None):
    before = deepcopy(state)
    outcome = None if rejection else "Too High"
    if not rejection:
        state.update(attempts=2, score=5, history=[90])
    return diagnostics.record_guess(
        events, before, state, outcome=outcome,
        displayed_hint="📈 Go HIGHER!" if outcome and show_hint else None,
        displayed_attempts_left=8 - before["attempts"],
        displayed_score=before["score"], rejection=rejection,
    )


def test_snapshot_includes_only_allowed_state_and_source_fields():
    state = round_state()
    state.update(recovery_code="DO_NOT_CAPTURE", credentials={"secret": "PRIVATE"})
    source = dict(SOURCE, remote="PRIVATE", path="PRIVATE")
    snapshot = diagnostics.capture_snapshot(state, [], source)
    assert snapshot["schema_version"] == 1
    assert snapshot["game"] == {
        "difficulty": "Normal", "secret": 50, "attempts": 1,
        "attempt_limit": 8, "score": 0, "status": "playing", "history": [],
    }
    assert snapshot["source"] == SOURCE
    assert snapshot["events"] == []
    encoded = json.dumps(snapshot)
    assert "DO_NOT_CAPTURE" not in encoded
    assert "PRIVATE" not in encoded


def test_snapshot_keeps_reversed_hint_and_wrong_reward():
    state = round_state()
    events = recorded_guess(state, [])
    event = diagnostics.capture_snapshot(state, events, SOURCE)["events"][-1]
    assert event["guess"] == 90
    assert event["outcome"] == "Too High"
    assert "HIGHER" in event["displayed_hint"]
    assert event["before"] == {"attempts": 1, "score": 0, "status": "playing"}
    assert event["after"] == {"attempts": 2, "score": 5, "status": "playing"}
    assert event["displayed"] == {"attempts_left": 7, "score": 0}


def test_snapshot_keeps_banner_that_disagrees_with_game_over():
    state = round_state()
    state.update(attempts=7, history=[90] * 6)
    before = deepcopy(state)
    state.update(attempts=8, score=5, status="lost", history=[90] * 7)
    events = diagnostics.record_guess(
        [], before, state, outcome="Too High", displayed_hint="📈 Go HIGHER!",
        displayed_attempts_left=1, displayed_score=0,
    )
    snapshot = diagnostics.capture_snapshot(state, events, SOURCE)
    assert snapshot["game"]["status"] == "lost"
    assert snapshot["events"][-1]["displayed"]["attempts_left"] == 1
    assert snapshot["events"][-1]["after"]["attempts"] == 8


def test_snapshot_is_detached_from_mutable_inputs():
    state = round_state()
    events = recorded_guess(state, [])
    source = dict(SOURCE)
    snapshot = diagnostics.capture_snapshot(state, events, source)
    expected = deepcopy(snapshot)
    state["history"].append(99)
    state["score"] = 999
    events[0]["after"]["score"] = 999
    source["revision"] = "c" * 40
    assert snapshot == expected


@pytest.mark.parametrize("reason", ["empty", "not_integer", "out_of_range"])
def test_rejected_input_records_category_without_arbitrary_text(reason):
    raw = {"empty": "", "not_integer": "PRIVATE password", "out_of_range": "999"}[reason]
    state = round_state()
    events = recorded_guess(state, [], raw, rejection=reason)
    event = events[0]
    assert event["kind"] == "guess_rejected"
    assert event["rejection"] == reason
    assert event["guess"] is None
    assert event["outcome"] is None
    assert event["displayed_hint"] is None
    assert event["before"] == event["after"]
    assert "PRIVATE" not in json.dumps(event)


def test_hidden_hint_is_not_recorded_as_displayed():
    state = round_state()
    events = recorded_guess(state, [], show_hint=False)
    assert events[0]["displayed_hint"] is None


def test_event_and_history_limits_keep_the_most_recent_twenty():
    state = round_state()
    events = []
    for score in range(25):
        state["score"] = score
        events = recorded_guess(state, events, "", rejection="empty")
    assert len(events) == 20
    assert [event["before"]["score"] for event in events] == list(range(5, 25))
    state["history"] = list(range(1, 26))
    snapshot = diagnostics.capture_snapshot(state, events * 2, SOURCE)
    assert snapshot["game"]["history"] == list(range(6, 26))
    assert len(snapshot["events"]) == 20


def test_extra_event_fields_are_excluded_recursively():
    state = round_state()
    events = recorded_guess(state, [])
    events[0]["raw_input"] = "PRIVATE"
    events[0]["before"]["cookie"] = "PRIVATE"
    events[0]["displayed"]["password"] = "PRIVATE"
    snapshot = diagnostics.capture_snapshot(state, events, SOURCE)
    assert "PRIVATE" not in json.dumps(snapshot)


@pytest.mark.parametrize(
    ("field", "value"),
    [("attempts", True), ("score", "5"), ("secret", 1.5),
     ("difficulty", "PRIVATE"), ("status", "unknown"),
     ("history", "90"), ("history", ["90"])],
)
def test_invalid_game_field_types_are_rejected_without_echoing_values(field, value):
    state = round_state()
    state[field] = value
    with pytest.raises(ValueError) as error:
        diagnostics.capture_snapshot(state, [], SOURCE)
    assert "PRIVATE" not in str(error.value)


def test_missing_required_field_is_a_validation_error():
    state = round_state()
    del state["secret"]
    with pytest.raises(ValueError):
        diagnostics.capture_snapshot(state, [], SOURCE)


def test_malformed_source_and_events_are_rejected():
    with pytest.raises(ValueError):
        diagnostics.capture_snapshot(round_state(), [], {"revision": None, "digest": "bad"})
    with pytest.raises(ValueError):
        diagnostics.capture_snapshot(round_state(), ["raw text"], SOURCE)


def test_payload_limit_counts_utf8_bytes():
    state = round_state()
    events = recorded_guess(state, [])
    events[0]["displayed_hint"] = "🎮" * 512
    with pytest.raises(ValueError, match="32 KiB"):
        diagnostics.capture_snapshot(state, events * 20, SOURCE)


def test_oversized_hint_is_rejected():
    state = round_state()
    events = recorded_guess(state, [])
    events[0]["displayed_hint"] = "x" * 513
    with pytest.raises(ValueError):
        diagnostics.capture_snapshot(state, events, SOURCE)


def test_source_digest_changes_only_with_authorized_game_files(tmp_path, monkeypatch):
    def no_git(*args, **kwargs):
        raise FileNotFoundError

    monkeypatch.setattr(subprocess, "run", no_git)
    for name in ("app.py", "game_state.py", "logic_utils.py"):
        (tmp_path / name).write_text("# game\n", encoding="utf-8")
    first = diagnostics.read_source_identity(tmp_path)
    assert first["revision"] is None
    assert len(first["digest"]) == 64
    (tmp_path / ".env").write_text("PRIVATE", encoding="utf-8")
    assert diagnostics.read_source_identity(tmp_path) == first
    (tmp_path / "logic_utils.py").write_text("# changed\n", encoding="utf-8")
    assert diagnostics.read_source_identity(tmp_path)["digest"] != first["digest"]


def test_source_revision_is_validated(tmp_path, monkeypatch):
    for name in ("app.py", "game_state.py", "logic_utils.py"):
        (tmp_path / name).write_text("", encoding="utf-8")
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs:
                        subprocess.CompletedProcess(args, 0, "a" * 40 + "\n", ""))
    assert diagnostics.read_source_identity(tmp_path)["revision"] == "a" * 40
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs:
                        subprocess.CompletedProcess(args, 0, "PRIVATE", ""))
    assert diagnostics.read_source_identity(tmp_path)["revision"] is None
