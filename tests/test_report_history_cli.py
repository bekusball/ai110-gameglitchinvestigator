from getpass import GetPassWarning
import json
import warnings

import pytest

from game_state import new_round
from repair import storage
from repair.diagnostics import capture_snapshot
from repair.reporting import ReportService
from scripts import report_history


@pytest.fixture
def history(tmp_path, monkeypatch):
    path = tmp_path / "reports.sqlite3"
    monkeypatch.setattr(storage, "DEFAULT_DB_PATH", path)
    service = ReportService(storage.ReportStore())
    first_code, second_code = service.create_identity(), service.create_identity()
    snapshot = capture_snapshot(new_round(randint=lambda low, high: 50), [], {
        "revision": "a" * 40, "digest": "b" * 64,
    })
    first = service.submit_report(
        first_code, submission_id="first", description="The hint was reversed 🎮",
        expected_behavior="Point toward the secret", snapshot=snapshot,
    )
    second = service.submit_report(
        second_code, submission_id="first", description="The score was wrong",
        snapshot=snapshot,
    )
    return first_code, second_code, first, second


def test_lists_only_the_players_reports_without_raw_diagnostics(history, monkeypatch, capsys):
    code, _, report, _ = history
    prompts = []

    def enter_code(prompt):
        prompts.append(prompt)
        return code

    monkeypatch.setattr(report_history, "getpass", enter_code)
    assert report_history.main([]) == 0
    output = capsys.readouterr()
    assert prompts == ["Recovery code: "]
    assert json.loads(output.out) == [report]
    assert code not in output.out + output.err


def test_fetches_one_report_by_id(history, monkeypatch, capsys):
    code, _, report, _ = history
    monkeypatch.setattr(report_history, "getpass", lambda prompt: code)
    assert report_history.main(["--report-id", report["id"]]) == 0
    assert json.loads(capsys.readouterr().out) == report


def test_other_players_report_and_missing_report_have_the_same_error(history, monkeypatch, capsys):
    code, _, _, other_report = history
    monkeypatch.setattr(report_history, "getpass", lambda prompt: code)
    for report_id in (other_report["id"], "missing"):
        assert report_history.main(["--report-id", report_id]) == 1
        output = capsys.readouterr()
        assert output.out == ""
        assert output.err.strip() == "Report unavailable."


def test_invalid_code_does_not_print_reports_or_the_entered_code(history, monkeypatch, capsys):
    invalid_code = "PRIVATE invalid code"
    monkeypatch.setattr(report_history, "getpass", lambda prompt: invalid_code)
    assert report_history.main([]) == 1
    output = capsys.readouterr()
    assert output.out == ""
    assert output.err.strip() == "Recovery code is invalid."


def test_prompt_rejects_echoing_fallback(monkeypatch, capsys):
    def unavailable(prompt):
        warnings.warn("Cannot hide the recovery code", GetPassWarning)
        pytest.fail("The prompt must stop before reading an echoing input")

    monkeypatch.setattr(report_history, "getpass", unavailable)
    assert report_history.main([]) == 1
    output = capsys.readouterr()
    assert output.out == ""
    assert "interactive terminal" in output.err
