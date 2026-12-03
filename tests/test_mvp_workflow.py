"""Exercise successful and rejected player repairs through the local MVP."""

from base64 import b64encode
from concurrent.futures import ThreadPoolExecutor
import json
import os
import re
from threading import Event

import pytest

from repair import dashboard, developer, investigation, preview_worker, validation, worker
from repair.ai_provider import ProviderReply
from repair.jobs import RepairQueue
from repair.runner import CheckResult, CheckSet
from repair.verification import VerificationStore
from repair.workspaces import REGRESSION_PATH, open_candidate_workspace
from scripts import developer_inbox, repair_worker
from scripts.demo_candidate_workspace import hint_demo_replacements
from repair_test_support import (
    IMAGE_ID, click, describe, docker_preview_url, find, guess, player_reports, ready_state, recover, start_game,
    wait_for, wait_for_report_details,
)


HEADING_COLORS = {
    "🎮 Game Glitch Investigator": "blue",
    "Settings": "orange",
    "Make a guess": "yellow",
}
CASES = {
    "hint": ("Guessing too high gives the wrong direction.", "A high guess should say Go LOWER."),
    "button": ("The submit button has the wrong case and icon.", "The label should be exactly SUBMIT GUESS 👍."),
    "score": ("I gained five points from an incorrect high guess.", "An incorrect high guess should deduct five points."),
    "attempts": ("Normal mode ended after seven wrong guesses.", "Allow seven wrong guesses before ending on the eighth."),
    "attempts_banner": ("The attempts counter is not counting properly.",
                        "The attempts counter should decrease immediately after I submit a wrong guess."),
    "headings": ("The main headings use the same default color.",
                 "Use blue for the title, orange for Settings, and yellow for Make a guess."),
}


def submit_report(game, service, description, expected):
    click(game, "Report a bug")
    describe(game, description, expected)
    click(game, "Submit report")
    owner = game.session_state["report_code"]
    return owner, service.list_reports(owner)[0]["id"]


def fixture_proposal(case, path):
    if case == "hint":
        files = hint_demo_replacements(path)
        files[REGRESSION_PATH] = """import pytest
from streamlit.testing.v1 import AppTest

from game_state import new_round


@pytest.mark.parametrize(("guess", "message"), [(69, "Go LOWER!"), (42, "Go HIGHER!")])
def test_wrong_guess_warning_points_toward_secret(guess, message):
    game = AppTest.from_file("app.py").run()
    game.session_state["game"] = new_round("Normal", randint=lambda low, high: 68)
    game.text_input(key="guess_input_Normal").set_value(str(guess))
    game.button[0].click().run()
    assert not game.exception
    assert game.warning[0].value == message
"""
        return files
    if case == "attempts_banner":
        source = (path / "app.py").read_text(encoding="utf-8")
        banner = """st.info(
    f"Guess a number between {low} and {high}. "
    f"Attempts left: {displayed_attempts_left}"
)"""
        hook = "    st.session_state.diagnostic_events = record_guess("
        assert source.count(banner) == source.count(hook) == 1
        source = source.replace(banner, "attempts_banner = st.empty()\n" + banner.replace("st.info", "attempts_banner.info"))
        source = source.replace(
            hook,
            "    displayed_attempts_left = attempt_limit - state[\"attempts\"]\n"
            "    " + banner.replace("st.info", "attempts_banner.info").replace("\n", "\n    ") + "\n" + hook,
        )
        regression = """
from streamlit.testing.v1 import AppTest

def test_attempts_banner_updates_after_a_wrong_guess():
    game = AppTest.from_file("app.py").run()
    assert not game.exception
    before = int(game.info[0].value.rsplit(":", 1)[1])
    value = "2" if game.session_state.game["secret"] == 1 else "1"
    game.text_input[0].set_value(value)
    game.button[0].click().run()
    assert not game.exception
    assert int(game.info[0].value.rsplit(":", 1)[1]) == before - 1
"""
        return {"app.py": source, REGRESSION_PATH: regression.lstrip()}
    if case == "headings":
        source = (path / "app.py").read_text(encoding="utf-8")
        expected = tuple(f":{color}[{heading}]" for heading, color in HEADING_COLORS.items())
        for original, styled in zip(HEADING_COLORS, expected, strict=True):
            assert source.count(f'"{original}"') == 1
            source = source.replace(f'"{original}"', f'"{styled}"')
        regression = f"""
from streamlit.testing.v1 import AppTest

def test_heading_colors():
    game = AppTest.from_file("app.py").run()
    assert not game.exception
    assert (game.title[0].value, game.sidebar.header[0].value, game.subheader[0].value) == {expected!r}
"""
        return {"app.py": source, REGRESSION_PATH: regression.lstrip()}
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


def play_preview(case, password, url):
    from streamlit.proto.BackMsg_pb2 import BackMsg
    from streamlit.proto.ForwardMsg_pb2 import ForwardMsg
    from websockets.sync.client import connect

    credentials = b64encode(f"preview:{password}".encode()).decode()
    with connect(f"{url.replace('http:', 'ws:')}/_stcore/stream", origin=url,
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
        if case == "headings":
            headings = [element.heading.body for element in elements if element.HasField("heading")]
            assert all(f":{color}[{heading}]" in headings for heading, color in HEADING_COLORS.items())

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
        elif case == "attempts_banner":
            initial = int(re.search(r"Attempts left: (\d+)", alerts(elements))[1])
            observed = re.findall(r"Attempts left: (\d+)", alerts(first))
            assert observed[-1] == str(initial - 1)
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


@pytest.mark.parametrize(("disposition", "status", "message", "terminal_event", "terminal_fields"), [
    ("unsupported", "unsupported", "The AI could not propose a testable repair for this report.",
     "worker.ai_decision", {"decision": "unsupported", "category": "not_testable"}),
    ("supported", "attempts_exhausted", "The candidate did not pass validation.",
     "worker.investigation_failed", {"result": "rejected", "reason": "proposal_policy"}),
])
def test_rejection_reaches_player_and_developer_without_a_preview(
    player_reports, tmp_path, monkeypatch, caplog, disposition, status, message, terminal_event, terminal_fields,
):
    store, service, _ = player_reports
    local_root = tmp_path / "evidence"
    monkeypatch.setenv("GGI_RUNNER_IMAGE_ID", IMAGE_ID)
    monkeypatch.setenv("GGI_MAX_REPAIR_ATTEMPTS", "1")
    caplog.set_level("INFO", logger="repair.queue")
    preflight_calls = []

    def preflight(workspace, check, *, image_id):
        assert check is CheckSet.ORDINARY
        preflight_calls.append(workspace.revision)
        return CheckResult(image_id, "exited", exit_code=0)

    monkeypatch.setattr(investigation, "run_candidate", preflight)
    monkeypatch.setattr(validation, "run_candidate", lambda *a, **k: pytest.fail("Rejected code must not run"))

    game = start_game(timeout=60)
    description, expected = "The hint points in the wrong direction.", "It should point toward the secret."
    owner, report_id = submit_report(game, service, description, expected)

    class FakeProvider:
        def check_configuration(self):
            pass

        def propose(self, inputs):
            assert inputs["report"]["description"] == description
            if disposition == "unsupported":
                proposal = {"disposition": disposition, "finding": "not_testable", "files": None}
            else:
                proposal = {"disposition": disposition, "finding": "Fixture proposal.", "files": {
                    "logic_utils.py": inputs["source"]["logic_utils.py"] + "\nimport pathlib\n",
                    REGRESSION_PATH: "def test_fixture(): assert True\n",
                }}
            return ProviderReply(json.dumps(proposal), "resp_fixture", "fixture")

    assert worker.process_one(RepairQueue(store), provider_factory=FakeProvider, local_root=local_root)
    assert len(preflight_calls) == 1
    assert service.get_report(owner, report_id)["investigation_status"] == status

    click(game, "Refresh reports")
    assert any(caption.value == message for caption in game.caption)
    assert all(button.label != "Start preview" for button in game.button)
    assert all(item.value != ":green-badge[Approved]" for item in game.markdown)
    assert not preview_worker.process_preview(VerificationStore(store), local_root=local_root)

    [record_path] = (local_root / "ai-investigations").glob("*.json")
    record = json.loads(record_path.read_text(encoding="utf-8"))
    if disposition == "supported":
        assert record["proposal"] is None
        assert record["reason"] == "proposal_policy.unapproved_import"
    else:
        assert record["proposal"] == {"finding": "not_testable", "files": None}
    assert record["candidate_digest"] is None
    [payload] = [json.loads(entry.getMessage().split(" ", 1)[1]) for entry in caplog.records
                 if entry.getMessage().startswith(terminal_event + " ")]
    assert payload == {"report_id": report_id, "attempt": 1, **terminal_fields}

    key_path = tmp_path / "developer-key.json"
    key = developer.initialize_developer_key(key_path)
    inbox = developer.DeveloperReportService(store.path, credential_path=key_path, local_root=local_root)
    monkeypatch.setattr(dashboard, "DeveloperReportService", lambda: inbox)
    find(game.sidebar.toggle, "Developer dashboard").set_value(True).run()
    find(game.text_input, "Developer key").set_value(key)
    click(game, "Unlock dashboard")
    find(game.checkbox, "Validated only").uncheck().run()
    find(game.selectbox, "Report").select(report_id).run()
    wait_for_report_details(game)
    assert any(caption.value == "A validated candidate is not available for this report." for caption in game.caption)
    assert {"Approve", "Reject", "Start review preview"}.isdisjoint(button.label for button in game.button)


@pytest.mark.skipif(os.environ.get("GGI_RUN_DOCKER_TESTS") != "1", reason="Requires Docker Desktop and local images")
@pytest.mark.parametrize("case", CASES)
def test_report_drives_docker_repair_and_review(
    case, player_reports, tmp_path, monkeypatch, capsys, caplog, docker_preview_url,
):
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
    owner, report_id = submit_report(game, service, description, expected)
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
                play_preview(case, review_session["password"], docker_preview_url)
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
            play_preview(case, session["password"], docker_preview_url)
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


@pytest.mark.skipif(os.environ.get("GGI_RUN_DOCKER_TESTS") != "1", reason="Requires Docker Desktop and local images")
def test_live_worker_validates_another_report_while_a_preview_is_playable(
    player_reports, tmp_path, monkeypatch, docker_preview_url,
):
    store, service, _ = player_reports
    stop = Event()
    descriptions = {CASES[case][0]: case for case in ("hint", "button")}

    class FakeProvider:
        def check_configuration(self):
            pass

        def propose(self, inputs):
            description = inputs["report"]["description"]
            with open_candidate_workspace() as baseline:
                files = fixture_proposal(descriptions[description], baseline.path)
            proposal = {"disposition": "supported", "finding": description, "files": files}
            return ProviderReply(json.dumps(proposal), "resp_concurrency_fixture", "fixture")

    def validated(owner, report_id):
        report = service.get_report(owner, report_id)
        assert report["investigation_status"] in {"queued", "investigating", "validated"}, report
        return report["investigation_status"] == "validated"

    first_game = start_game(timeout=60)
    first_owner, first_id = submit_report(first_game, service, *CASES["hint"])
    monkeypatch.setattr(repair_worker, "_POLL_SECONDS", 0.1)
    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(repair_worker._run_live_worker, RepairQueue(store), VerificationStore(store),
                                 FakeProvider, stop=stop, local_root=tmp_path / "evidence")
        try:
            wait_for(lambda: validated(first_owner, first_id), timeout=120)
            click(first_game, "Refresh reports")
            click(first_game, "Start preview")
            first_preview = wait_for(lambda: ready_state(service, first_owner, first_id), timeout=90)
            play_preview("hint", first_preview["password"], docker_preview_url)

            second_game = start_game(timeout=60)
            second_owner, second_id = submit_report(second_game, service, *CASES["button"])
            wait_for(lambda: validated(second_owner, second_id), timeout=120)
            assert service.preview_state(first_owner, first_id)["id"] == first_preview["id"]
            play_preview("hint", first_preview["password"], docker_preview_url)

            click(second_game, "Refresh reports")
            click(second_game, "Start preview")
            assert any("preview is already in use" in error.value for error in second_game.error)
            assert service.preview_state(second_owner, second_id)["id"] is None

            click(first_game, "Refresh reports")
            click(first_game, "Stop preview")
            wait_for(lambda: service.preview_state(first_owner, first_id)["status"] == "closed", timeout=30)
            click(second_game, "Start preview")
            second_preview = wait_for(lambda: ready_state(service, second_owner, second_id), timeout=90)
            assert second_preview["id"] != first_preview["id"]
            play_preview("button", second_preview["password"], docker_preview_url)
        finally:
            stop.set()
        future.result(timeout=30)
    state = service.preview_state(second_owner, second_id)
    assert state["status"] == "closed" and state["password"] is None
