"""Bounded, explicitly selected diagnostics for player reports."""

import hashlib
from itertools import product
import json
from pathlib import Path
import re
import subprocess

from game_state import ATTEMPT_LIMITS


MAX_EVENTS = 20
MAX_HISTORY = 20
MAX_HINT_CHARS = 512
MAX_SNAPSHOT_BYTES = 32 * 1024
GAME_SOURCE_FILES = ("app.py", "game_state.py", "logic_utils.py")


def _mapping(value, field):
    if not isinstance(value, dict):
        raise ValueError(f"Invalid diagnostic field: {field}")
    return value


def _required(value, field):
    if field not in value:
        raise ValueError(f"Missing diagnostic field: {field}")
    return value[field]


def _integer(value, field):
    # bool is an int subclass, but is not a valid counter, score, or guess.
    if type(value) is not int or not -(2 ** 63) <= value < 2 ** 63:
        raise ValueError(f"Invalid diagnostic integer: {field}")
    return value


def _choice(value, choices, field):
    if not isinstance(value, str) or value not in choices:
        raise ValueError(f"Invalid diagnostic field: {field}")
    return value


def _counts(state):
    state = _mapping(state, "state")
    return {
        "attempts": _integer(_required(state, "attempts"), "attempts"),
        "score": _integer(_required(state, "score"), "score"),
        "status": _choice(_required(state, "status"),
                          ("playing", "won", "lost"), "status"),
    }


def capture_game_state(state):
    """Select and copy game fields, retaining symptoms rather than fixing them."""
    state = _mapping(state, "game")
    difficulty = _choice(_required(state, "difficulty"), ATTEMPT_LIMITS, "difficulty")
    history = _required(state, "history")
    if not isinstance(history, list):
        raise ValueError("Invalid diagnostic field: history")
    return {
        "difficulty": difficulty,
        "secret": _integer(_required(state, "secret"), "secret"),
        **_counts(state),
        "attempt_limit": ATTEMPT_LIMITS[difficulty],
        "history": [_integer(guess, "history") for guess in history[-MAX_HISTORY:]],
    }


def _event(event):
    event = _mapping(event, "event")
    kind = _choice(_required(event, "kind"),
                   ("guess_submitted", "guess_rejected"), "kind")
    guess = _required(event, "guess")
    outcome = _required(event, "outcome")
    rejection = _required(event, "rejection")
    hint = _required(event, "displayed_hint")
    if hint is not None and (not isinstance(hint, str) or len(hint) > MAX_HINT_CHARS):
        raise ValueError("Invalid diagnostic field: displayed_hint")
    if kind == "guess_submitted":
        guess = _integer(guess, "guess")
        outcome = _choice(outcome, ("Win", "Too High", "Too Low"), "outcome")
        if rejection is not None:
            raise ValueError("Accepted guesses cannot have a rejection category")
    else:
        rejection = _choice(rejection, ("empty", "not_integer", "out_of_range"),
                            "rejection")
        if guess is not None or outcome is not None or hint is not None:
            raise ValueError("Rejected guesses must contain only an input category")
    displayed = _mapping(_required(event, "displayed"), "displayed")
    return {
        "kind": kind,
        "guess": guess,
        "outcome": outcome,
        "rejection": rejection,
        "displayed_hint": hint,
        "before": _counts(_required(event, "before")),
        "after": _counts(_required(event, "after")),
        "displayed": {
            "attempts_left": _integer(_required(displayed, "attempts_left"),
                                      "attempts_left"),
            "score": _integer(_required(displayed, "score"), "displayed_score"),
        },
    }


def _events(events):
    if not isinstance(events, list):
        raise ValueError("Invalid diagnostic field: events")
    return [_event(event) for event in events[-MAX_EVENTS:]]


def record_guess(events, before, after, *, outcome, displayed_hint,
                 displayed_attempts_left, displayed_score, rejection=None):
    """Return a new bounded event list without retaining raw player input."""
    before = capture_game_state(before)
    after = capture_game_state(after)
    if outcome is not None and not after["history"]:
        raise ValueError("Accepted guess is missing from game history")
    event = _event({
        "kind": "guess_submitted" if outcome is not None else "guess_rejected",
        "guess": after["history"][-1] if outcome is not None else None,
        "outcome": outcome,
        "rejection": rejection,
        "displayed_hint": displayed_hint,
        "before": before,
        "after": after,
        "displayed": {
            "attempts_left": displayed_attempts_left,
            "score": displayed_score,
        },
    })
    return (_events(events) + [event])[-MAX_EVENTS:]


def _source(source):
    source = _mapping(source, "source")
    revision = _required(source, "revision")
    digest = _required(source, "digest")
    if revision is not None and (
        not isinstance(revision, str) or not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", revision)
    ):
        raise ValueError("Invalid source revision")
    if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise ValueError("Invalid source digest")
    return {"revision": revision, "digest": digest}


def _read_game_files(root):
    try:
        return tuple((root / name).read_bytes() for name in GAME_SOURCE_FILES)
    except OSError:
        raise ValueError("Game source is unavailable for diagnostic capture") from None


def _game_digest(files):
    digest = hashlib.sha256()
    for name, content in zip(GAME_SOURCE_FILES, files, strict=True):
        digest.update(name.encode("ascii") + b"\0")
        digest.update(len(content).to_bytes(8, "big"))
        digest.update(content)
    return digest.hexdigest()


def matches_pinned_game(digest: str, pinned_root: Path) -> bool:
    """Match the frozen raw digest, allowing Git's checkout line endings per file."""
    files = _read_game_files(pinned_root)
    if digest == _game_digest(files):
        return True
    variants = []
    for content in files:
        lf = content.replace(b"\r\n", b"\n")
        variants.append((lf, lf.replace(b"\n", b"\r\n")))
    return any(digest == _game_digest(candidate) for candidate in product(*variants))


def repair_observations(snapshot: dict) -> dict:
    """Project the frozen game diagnostics used by the live repair provider."""
    game = snapshot["game"]
    fields = ("difficulty", "secret", "attempts", "attempt_limit", "score", "status", "history")
    return {"game": {name: game[name] for name in fields}, "recent_guesses": _events(snapshot["events"])[-6:]}


def read_source_identity(root=None):
    """Identify only the three game source files; Git absence is explicit."""
    root = Path(root) if root is not None else Path(__file__).resolve().parents[1]
    digest = _game_digest(_read_game_files(root))

    revision = None
    try:
        result = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--verify", "HEAD"],
            capture_output=True, text=True, timeout=2, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        pass
    else:
        value = result.stdout.strip()
        if result.returncode == 0 and re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", value):
            revision = value
    return {"revision": revision, "digest": digest}


def capture_snapshot(state, events, source=None):
    """Freeze an allowlisted snapshot, rejecting payloads above 32 KiB.

    Call when the report form opens. A source digest distinguishes uncommitted
    game changes even when the Git revision has not changed.
    """
    snapshot = {
        "schema_version": 1,
        "game": capture_game_state(state),
        "events": _events(events),
        "source": _source(read_source_identity() if source is None else source),
    }
    encoded = json.dumps(snapshot, ensure_ascii=False, separators=(",", ":"))
    if len(encoded.encode("utf-8")) > MAX_SNAPSHOT_BYTES:
        raise ValueError("Diagnostic snapshot exceeds the 32 KiB limit")
    return snapshot
