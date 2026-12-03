"""Play four independently proposed repairs through the local MVP."""

from base64 import b64encode
from concurrent.futures import ThreadPoolExecutor
import json
import os
import re

import pytest

from repair import dashboard, developer, preview_worker, worker
from repair.ai_provider import ProviderReply
from repair.jobs import RepairQueue
from repair.previews import PREVIEW_URL
from repair.verification import VerificationStore
from repair.workspaces import REGRESSION_PATH, open_candidate_workspace
from scripts import developer_inbox
from scripts.demo_candidate_workspace import hint_demo_replacements
from repair_test_support import (
    click, describe, find, guess, player_reports, ready_state, recover, start_game, wait_for, wait_for_report_details,
)


CASES = {
    "hint": ("Guessing too high gives the wrong direction.", "A high guess should say Go LOWER."),
    "button": ("The submit button has the wrong case and icon.", "The label should be exactly SUBMIT GUESS 👍."),
    "score": ("I gained five points from an incorrect high guess.", "An incorrect high guess should deduct five points."),
    "attempts": ("Normal mode ended after seven wrong guesses.", "Allow seven wrong guesses before ending on the eighth."),
}


def fixture_proposal(case, path):
    if case == "hint":
        return hint_demo_replacements(path)
    if case == "button":
        name = "app.py"
        old, new = "Submit Guess 🚀", "SUBMIT GUESS 👍"
        regression = """
from streamlit.testing.v1 import AppTest

def test_exact_submit_label():
    game = AppTest.from_file("app.py").run()
    assert not game.exception
    assert game.button[0].label == "SUBMIT GUESS 👍"
"""
    elif case == "score":
        name = "logic_utils.py"
        old, new = "current_score + (5 if attempt_number % 2 == 0 else -5)", "current_score - 5"
        regression = """
from game_state import new_round, submit_guess

def test_high_guess_costs_five():
    game = new_round(randint=lambda low, high: 50)
    submit_guess(game, "90")
    assert game["score"] == -5
"""
    else:
        name = "game_state.py"
        old, new = 'state["attempts"] >= ATTEMPT_LIMITS', 'len(state["history"]) >= ATTEMPT_LIMITS'
        regression = """
from game_state import new_round, submit_guess

def test_normal_allows_eight_guesses():
    game = new_round(randint=lambda low, high: 50)
    for _ in range(7):
        submit_guess(game, "90")
    assert game["status"] == "playing"
    submit_guess(game, "90")
    assert game["status"] == "lost"
"""
    source = (path / name).read_text(encoding="utf-8")
    assert source.count(old) == 1
    return {name: source.replace(old, new), REGRESSION_PATH: regression.lstrip()}


def play_preview(case, password):
    from streamlit.proto.BackMsg_pb2 import BackMsg
    from streamlit.proto.ForwardMsg_pb2 import ForwardMsg
    from websockets.sync.client import connect

    credentials = b64encode(f"preview:{password}".encode()).decode()
    with connect(f"{PREVIEW_URL.replace('http:', 'ws:')}/_stcore/stream", origin=PREVIEW_URL,
                 additional_headers={"Authorization": f"Basic {credentials}"}, proxy=None, open_timeout=5) as socket:
        def rerun(widgets=()):
            action = BackMsg()
            action.rerun_script.SetInParent()
            for widget_id, value in widgets:
                widget = action.rerun_script.widget_states.widgets.add(id=widget_id)
                if isinstance(value, bool):
                    widget.trigger_value = value
                else:
                    widget.string_value = value
            socket.send(action.SerializeToString())
            elements = []
            for _ in range(150):
                message = ForwardMsg.FromString(socket.recv(timeout=10))
                if message.WhichOneof("type") == "script_finished":
                    return elements
                if message.WhichOneof("type") == "delta" and message.delta.HasField("new_element"):
                    elements.append(message.delta.new_element)
            pytest.fail("The preview did not finish rendering.")

        def markdown(elements):
            return "\n".join(element.markdown.body for element in elements if element.HasField("markdown"))

        def alerts(elements):
            return "\n".join(element.alert.body for element in elements if element.HasField("alert"))

        elements = rerun()
        def secret_from(elements):
            return int(re.search(r"Secret:\s*\x60?(\d+)", markdown(elements))[1])

        if case == "score":
            for _ in range(10):
                if secret_from(elements) < 100:
                    break
                restart = next(element.button for element in elements if element.HasField("button")
                               and element.button.label.startswith("New Game"))
                rerun(((restart.id, True),))
                elements = rerun()
            assert secret_from(elements) < 100, "The scoring preview needs a valid high guess"
        expected_label = "SUBMIT GUESS 👍" if case == "button" else "Submit Guess 🚀"
        button = next(element.button for element in elements if element.HasField("button")
                      and element.button.label == expected_label)
        field = next(element.text_input for element in elements if element.HasField("text_input")
                     and element.text_input.label.startswith("Enter your guess"))
        secret = secret_from(elements)
        value = secret + 1 if secret < 100 else secret - 1
        submission = ((field.id, str(value)), (button.id, True))
        first = rerun(submission)
        if case == "hint":
            assert ("Go LOWER!" if value > secret else "Go HIGHER!") in alerts(first)
        elif case == "score":
            after = rerun(((field.id, str(value)),))
            assert re.search(r"Score:\s*\x60?-5\b", markdown(after))
        elif case == "attempts":
            assert "Out of attempts" not in alerts(first)
            for _ in range(6):
                assert "Out of attempts" not in alerts(rerun(submission))
            assert "Out of attempts" in alerts(rerun(submission))
        else:
            assert "Go " in alerts(first)


@pytest.mark.skipif(os.environ.get("GGI_RUN_DOCKER_TESTS") != "1", reason="Requires Docker Desktop and local images")
@pytest.mark.parametrize("case", CASES)
def test_report_drives_docker_repair_and_review(case, player_reports, tmp_path, monkeypatch, capsys, caplog):
    caplog.set_level("INFO", logger="repair.queue")
    store, service, _ = player_reports
    local_root = tmp_path / "evidence"
    game = start_game(timeout=60)
    if case == "hint":
        guess(game, 90)
        assert "HIGHER" in game.warning[0].value
    elif case == "score":
        guess(game, 90)
        assert game.session_state["game"]["score"] == 5
    elif case == "attempts":
        for _ in range(7):
            guess(game, 90)
        assert game.session_state["game"]["status"] == "lost"
    else:
        find(game.button, "Submit Guess 🚀")
    description, expected = CASES[case]
    click(game, "Report a bug")
    describe(game, description, expected)
    click(game, "Submit report")
    owner = game.session_state["report_code"]
    report_id = service.list_reports(owner)[0]["id"]
    received = []
    repairs_by_report = {fields: scenario for scenario, fields in CASES.items()}

    class FakeProvider:
        def check_configuration(self):
            pass

        def propose(self, inputs):
            received.append(inputs)
            assert service.get_report(owner, report_id)["investigation_status"] == "investigating"
            report = inputs["report"]
            report_fields = (report["description"], report["expected_behavior"])
            selected = repairs_by_report[report_fields]
            with open_candidate_workspace() as baseline:
                files = fixture_proposal(selected, baseline.path)
            proposal = {"disposition": "supported", "finding": report["description"], "files": files}
            return ProviderReply(json.dumps(proposal), "resp_fixture", "fixture")

    assert worker.process_one(RepairQueue(store), provider_factory=FakeProvider, local_root=local_root)
    assert len(received) == 1
    assert received[0]["report"]["description"] == description
    assert received[0]["report"]["expected_behavior"] == expected
    assert set(received[0]["source"]) == {"app.py", "game_state.py", "logic_utils.py"}
    assert owner not in json.dumps(received)
    assert service.get_report(owner, report_id)["investigation_status"] == "validated"
    events = [entry.getMessage().split(" ", 1) for entry in caplog.records
              if entry.getMessage().startswith("worker.ai_")]
    assert [event for event, _ in events] == ["worker.ai_request", "worker.ai_decision", "worker.ai_validation"]
    for _, payload in events:
        fields = json.loads(payload)
        assert fields["report_id"] == report_id and fields["attempt"] == 1
        assert description not in payload and owner not in payload
    credential = tmp_path / "developer-key.json"
    key = developer.initialize_developer_key(credential)
    inbox = developer.DeveloperReportService(store.path, credential_path=credential, local_root=local_root)
    if case == "hint":
        monkeypatch.setattr(dashboard, "DeveloperReportService", lambda: inbox)
        review = start_game(timeout=60)
        find(review.sidebar.toggle, "Developer dashboard").set_value(True).run()
        find(review.text_input, "Developer key").set_value(key)
        click(review, "Unlock dashboard")
        find(review.selectbox, "Report").select(report_id).run()
        wait_for_report_details(review)
        click(review, "Start review preview")
        with ThreadPoolExecutor(max_workers=1) as executor:
            future = executor.submit(preview_worker.process_preview, VerificationStore(store), local_root=local_root)
            try:
                review_session = wait_for(lambda: ready_state(inbox, key, report_id), timeout=90)
                click(review, "Refresh dashboard")
                wait_for_report_details(review)
                assert find(review.get("link_button"), "Open review preview")
                play_preview(case, review_session["password"])
                click(review, "Approve")
                assert review.dataframe[0].value["Decision"].tolist() == ["Approved"]
                assert service.preview_state(owner, report_id)["password"] is None
                click(game, "Refresh reports")
                assert all(item.value != ":green-badge[Approved]" for item in game.markdown)
            finally:
                state = inbox.preview_state(key, report_id)
                if state and state["id"]:
                    inbox.stop_preview(key, report_id, state["id"])
            assert future.result(timeout=20)

    click(game, "Refresh reports")
    click(game, "Start preview")
    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(preview_worker.process_preview, VerificationStore(store), local_root=local_root)
        try:
            session = wait_for(lambda: ready_state(service, owner, report_id), timeout=90)
            click(game, "Refresh reports")
            assert find(game.get("link_button"), "Open private preview")
            play_preview(case, session["password"])
            find(game.radio, "Did this fix the bug?").set_value("Resolved")
            click(game, "Save feedback")
        finally:
            state = service.preview_state(owner, report_id)
            if state and state["id"]:
                service.stop_preview(owner, report_id, state["id"])
        assert future.result(timeout=20)
    monkeypatch.setattr(developer_inbox, "DeveloperReportService", lambda: inbox)
    monkeypatch.setattr(developer_inbox, "getpass", lambda _: key)
    assert developer_inbox.main(["show", report_id]) == 0
    shown = json.loads(capsys.readouterr().out)
    assert shown["expected_behavior"] == expected
    candidate = shown["candidate"]
    assert candidate["feedback"] == "resolved" and candidate["preview_id"] == session["id"]
    assert candidate["checks"]["baseline.regression"]["exit_code"] == 1
    assert candidate["checks"]["candidate.regression"]["exit_code"] == 0
    history = start_game(timeout=60)
    recover(history, owner)
    if case != "hint":
        assert all(item.value != ":green-badge[Approved]" for item in history.markdown)
        assert developer_inbox.main(["approve", report_id]) == 0
        approval = json.loads(capsys.readouterr().out)
        assert approval["candidate_digest"] == candidate["candidate_digest"] and approval["decision"] == "approved"
        click(history, "Refresh reports")
    [badge] = [item for item in history.markdown if item.value == ":green-badge[Approved]"]
    assert badge.proto.help == "The developer approved this fix for a future update."
