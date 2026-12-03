"""Shared test fixtures for saved evidence, player reports, and game controls."""

import json
from pathlib import Path
import socket
from time import monotonic, sleep
from unittest.mock import patch
from uuid import uuid4

import pytest
from streamlit.testing.v1 import AppTest

from game_state import new_round, submit_guess
from repair import storage
from repair.diagnostics import capture_game_state, capture_snapshot, record_guess
from repair.profiles import RepairProfile
from repair.reporting import ReportService
from repair.validation import required_check_exits, workspace_digest
from repair.workspaces import BASELINE_REVISION, REGRESSION_PATH, open_candidate_workspace
from scripts.demo_candidate_workspace import hint_demo_replacements


APP = str(Path(__file__).resolve().parents[1] / "app.py")

RUN_ID = "1" * 32
VALIDATION_ID = "2" * 32
IMAGE_ID = "sha256:" + "a" * 64


@pytest.fixture
def records(tmp_path):
    investigations, validations = (tmp_path / "ai-investigations", tmp_path / "validation")
    investigations.mkdir()
    validations.mkdir()
    evidence = validations / f"{VALIDATION_ID}.json"
    evidence.write_text(json.dumps({
        "schema_version": 1, "run_id": VALIDATION_ID, "verdict": "validated",
        "revision": BASELINE_REVISION, "image_id": IMAGE_ID, "candidate_digest": "a" * 64,
        "checks": {
            f"{side}.{check}": {
                "status": "exited", "image_id": IMAGE_ID,
                "exit_code": int(side == "baseline" and check != "ordinary"),
            }
            for side in ("baseline", "candidate") for check in ("ordinary", "trusted_hint", "regression")
        },
    }), encoding="utf-8")
    (investigations / f"{RUN_ID}.json").write_text(json.dumps({
        "schema_version": 1, "run_id": RUN_ID, "status": "validated", "revision": BASELINE_REVISION,
        "image_id": IMAGE_ID, "validation_evidence": str(evidence),
        "proposal": {"finding": "Reversed hints.", "files": {
            "logic_utils.py": "# fixed\n", REGRESSION_PATH: "def test_hint(): assert True\n",
        }},
    }), encoding="utf-8")
    return tmp_path


def update_record(records, directory, run_id, **changes):
    path = records / directory / f"{run_id}.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data.update(changes)
    path.write_text(json.dumps(data), encoding="utf-8")


@pytest.fixture
def verified_records(records):
    with open_candidate_workspace() as baseline:
        files = hint_demo_replacements(baseline.path)
    with open_candidate_workspace(files) as candidate:
        digest = workspace_digest(candidate.path)
    update_record(records, "ai-investigations", RUN_ID, proposal={"finding": "Hint fix", "files": files})
    update_record(records, "validation", VALIDATION_ID, candidate_digest=digest)
    return records


@pytest.fixture
def player_report_records(records):
    profile = RepairProfile.PLAYER_REPORT
    with open_candidate_workspace() as baseline:
        app = (baseline.path / "app.py").read_text(encoding="utf-8")
    files = {
        "app.py": app.replace("Submit Guess 🚀", "SUBMIT GUESS 👍"),
        REGRESSION_PATH: (
            "from streamlit.testing.v1 import AppTest\n\n"
            "def test_submit_label():\n"
            "    assert AppTest.from_file('app.py').run().button[0].label == 'SUBMIT GUESS 👍'\n"
        ),
    }
    with open_candidate_workspace(files, profile=profile) as candidate:
        digest = workspace_digest(candidate.path)
    update_record(records, "ai-investigations", RUN_ID, schema_version=profile.value,
                  proposal={"finding": "The submit label uses different text.", "files": files},
                  candidate_digest=digest)
    checks = {
        name: {"status": "exited", "image_id": IMAGE_ID, "exit_code": code}
        for name, code in required_check_exits(profile).items()
    }
    update_record(records, "validation", VALIDATION_ID, schema_version=profile.value, candidate_digest=digest,
                  checks=checks)
    return records


def snapshot(guess=None, *, hint=None):
    state = new_round(randint=lambda low, high: 50)
    events = []
    if guess is not None:
        before = capture_game_state(state)
        outcome, _ = submit_guess(state, str(guess))
        events = record_guess(
            [], before, state, outcome=outcome, displayed_hint=hint,
            displayed_attempts_left=7, displayed_score=0,
        )
    return capture_snapshot(state, events, {"revision": "a" * 40, "digest": "b" * 64})


@pytest.fixture
def player_reports(tmp_path, monkeypatch):
    store = storage.ReportStore(tmp_path / "reports.sqlite3")
    monkeypatch.setenv("GGI_REPORT_DATABASE", str(store.path))
    service = ReportService(store)
    return store, service, service.create_identity()


@pytest.fixture
def docker_preview_url(monkeypatch):
    from repair import dashboard, previews, report_ui

    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    url = f"http://localhost:{port}"
    monkeypatch.setattr(previews, "PREVIEW_PORT", port)
    monkeypatch.setattr(previews, "_LABEL", f"io.ggi.preview-test={uuid4().hex}")
    for module in (previews, dashboard, report_ui):
        monkeypatch.setattr(module, "PREVIEW_URL", url)
    return url


def ready_state(service, code, report_id):
    state = service.preview_state(code, report_id)
    return state if state and state["password"] else None


def wait_for(function, *, timeout=15):
    deadline = monotonic() + timeout
    while monotonic() < deadline:
        if value := function():
            return value
        sleep(0.1)
    pytest.fail("Preview did not reach the expected state.")


def start_game(*, timeout=15):
    with patch("random.randint", return_value=50):
        app = AppTest.from_file(APP, default_timeout=timeout).run()
    assert not app.exception
    return app


def wait_for_report_details(app):
    def ready():
        if any(item.value == "Loading report details…" for item in app.info):
            app.run()
        assert not app.exception
        return all(item.value != "Loading report details…" for item in app.info)

    # AppTest has no browser timer to run the polling fragment.
    wait_for(ready, timeout=60)


def find(elements, label):
    element = next((item for item in elements if item.label == label), None)
    assert element is not None, f"Expected the {label!r} control"
    return element


def click(app, label):
    find(app.button, label).click().run()
    assert not app.exception


def guess(app, value):
    find(app.text_input, "Enter your guess:").set_value(str(value))
    click(app, "Submit Guess 🚀")


def describe(app, text, expected=""):
    find(app.text_area, "What went wrong?").set_value(text)
    find(app.text_area, "What did you expect?").set_value(expected)


def recover(app, code):
    field = find(app.text_input, "Recovery code")
    field.set_value(code)
    click(app, "Restore report history")
