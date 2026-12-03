from contextlib import contextmanager
from dataclasses import replace
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

import pytest

from repair import validation
from repair.profiles import RepairProfile
from repair.runner import CaseReport, CheckResult, CheckSet, PytestReport, RunnerError, _extract_report, _safe_output
from repair.workspaces import BASELINE_REVISION, REGRESSION_PATH, CandidateWorkspace


IMAGE_ID = "sha256:" + "a" * 64
REGRESSION_ID = f"{REGRESSION_PATH}::test_hints"
REPLACEMENTS = {"logic_utils.py": "fixed\n", REGRESSION_PATH: "def test_hints(): pass\n"}
ORDINARY_NODE_IDS = tuple(
    f"{validation.ORDINARY_TEST_PATHS[index % len(validation.ORDINARY_TEST_PATHS)]}::test_{index}"
    for index in range(190)
)


def test_candidate_exit_success_without_test_evidence_is_rejected():
    result = CheckResult(IMAGE_ID, "exited", exit_code=0, output="190 passed")
    with pytest.raises(ValueError, match="test evidence"):
        validation._check_cases(result, expected_exit=0)


@pytest.fixture
def prepared(tmp_path, monkeypatch):
    @contextmanager
    def open_workspace(replacements=None, *, profile=RepairProfile.HINT_DEMO):
        with TemporaryDirectory(dir=tmp_path) as directory:
            path = Path(directory)
            (path / "logic_utils.py").write_text("original\n", encoding="utf-8")
            for filename in (*validation.ORDINARY_TEST_PATHS, validation.TRUSTED_HINT_PATH):
                test = path / filename
                test.parent.mkdir(parents=True, exist_ok=True)
                test.write_text("# approved test\n", encoding="utf-8")
            for filename, content in (replacements or {}).items():
                target = path / filename
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(content, encoding="utf-8")
            yield CandidateWorkspace(path, BASELINE_REVISION, "")

    monkeypatch.setenv("GGI_RUNNER_IMAGE_ID", IMAGE_ID)
    monkeypatch.setattr(validation, "open_candidate_workspace", open_workspace)
    return open_workspace, tmp_path / "evidence"


def _cases(ids, outcome):
    return tuple(CaseReport(nodeid, outcome) for nodeid in ids)


def _valid_checks(workspace, checks, *, collect_report, image_id):
    assert collect_report and image_id == IMAGE_ID
    assert (workspace.path / REGRESSION_PATH).read_text(encoding="utf-8") == REPLACEMENTS[REGRESSION_PATH]
    baseline = (workspace.path / "logic_utils.py").read_text(encoding="utf-8") == "original\n"
    ids = {
        CheckSet.ORDINARY: ORDINARY_NODE_IDS,
        CheckSet.TRUSTED_HINT: sorted(validation._HINT_IDS),
        CheckSet.REGRESSION: (REGRESSION_ID,),
    }[checks]
    fails = baseline and checks is not CheckSet.ORDINARY
    report = PytestReport(0, _cases(ids, "assertion_failure" if fails else "passed"))
    return CheckResult(image_id, "exited", exit_code=int(fails), report=report, output="bounded log")


def test_records_all_six_checks_and_matches_only_the_exact_candidate(prepared, monkeypatch):
    open_workspace, evidence_dir = prepared
    monkeypatch.setattr(validation, "run_candidate", _valid_checks)
    evidence, path = validation.validate_candidate(REPLACEMENTS, evidence_dir=evidence_dir)
    assert evidence.verdict == "validated"
    assert evidence.baseline_digest != evidence.candidate_digest
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert path == evidence_dir / f"{evidence.run_id}.json"
    assert saved["image_id"] == IMAGE_ID and saved["revision"] == BASELINE_REVISION
    assert set(saved["checks"]) == {f"{side}.{check.value}" for side in ("baseline", "candidate") for check in CheckSet}
    assert saved["checks"]["baseline.regression"]["exit_code"] == 1
    assert saved["checks"]["candidate.regression"]["output"] == "bounded log"
    assert set(saved["test_digests"]) == {"ordinary", "trusted_hint", "regression"}
    with open_workspace(REPLACEMENTS) as candidate:
        assert validation.matches_validated_candidate(evidence, candidate, image_id=IMAGE_ID)
        assert not validation.matches_validated_candidate(evidence, candidate, image_id="sha256:" + "b" * 64)
        (candidate.path / "logic_utils.py").write_text("changed after validation\n")
        assert not validation.matches_validated_candidate(evidence, candidate, image_id=IMAGE_ID)


def test_player_report_validation_uses_only_stable_suite_and_report_regression(prepared, monkeypatch):
    _, evidence_dir = prepared
    monkeypatch.setattr(validation, "run_candidate", _valid_checks)
    evidence, _ = validation.validate_candidate(REPLACEMENTS, evidence_dir=evidence_dir, profile=RepairProfile.PLAYER_REPORT)
    assert evidence.verdict == "validated"
    assert evidence.schema_version == 2
    assert set(evidence.checks) == {
        f"{side}.{check}" for side in ("baseline", "candidate") for check in ("ordinary", "regression")
    }


_FAILURES = [
    ("already_passes", "Expected test exit 1"),
    ("candidate_still_fails", "Expected test exit 0"),
    ("ordinary_failure", "Expected test exit 0"),
    ("timeout", "timed_out"),
    ("different_ids", "different test IDs"),
    ("skipped", "skip, xfail, or execution error"),
    ("xfail", "skip, xfail, or execution error"),
    ("execution_error", "skip, xfail, or execution error"),
    ("collection_error", "Test collection failed"),
    ("nothing_collected", "no runnable cases"),
    ("wrong_image", "runner image changed"),
]


@pytest.mark.parametrize(("profile", "defect", "expected_reason"), [
    (profile, defect, expected_reason)
    for profile in RepairProfile for defect, expected_reason in _FAILURES
] + [(RepairProfile.HINT_DEMO, "hint_case_missing", "Both trusted reversed-hint cases")])
def test_rejects_unusable_validation_runs(prepared, monkeypatch, profile, defect, expected_reason):
    open_workspace, evidence_dir = prepared

    def checks(workspace, check, **kwargs):
        result = _valid_checks(workspace, check, **kwargs)
        assert result.report is not None
        if defect == "ordinary_failure" and check is CheckSet.ORDINARY:
            broken = (CaseReport(ORDINARY_NODE_IDS[0], "assertion_failure"), *result.report.cases[1:])
            return replace(result, exit_code=1, report=PytestReport(0, broken))
        if defect == "timeout":
            return CheckResult(IMAGE_ID, "timed_out")
        if defect == "wrong_image":
            return replace(result, image_id="sha256:" + "b" * 64)
        if defect == "hint_case_missing" and check is CheckSet.TRUSTED_HINT:
            return replace(result, report=PytestReport(0, result.report.cases[:1]))
        if check is not CheckSet.REGRESSION:
            return result
        if defect == "already_passes":
            return replace(result, exit_code=0, report=PytestReport(0, _cases((REGRESSION_ID,), "passed")))
        if defect == "candidate_still_fails" and result.exit_code == 0:
            return replace(result, exit_code=1, report=PytestReport(0, _cases((REGRESSION_ID,), "assertion_failure")))
        if defect == "different_ids" and result.exit_code == 0:
            return replace(result, report=PytestReport(0, _cases((f"{REGRESSION_PATH}::test_other",), "passed")))
        if defect in {"skipped", "xfail", "execution_error"}:
            outcome = "error" if defect == "execution_error" else defect
            return replace(result, report=PytestReport(0, _cases((REGRESSION_ID,), outcome)))
        if defect in {"collection_error", "nothing_collected"}:
            return replace(result, report=PytestReport(int(defect == "collection_error"), ()))
        return result

    monkeypatch.setattr(validation, "run_candidate", checks)
    evidence, path = validation.validate_candidate(REPLACEMENTS, evidence_dir=evidence_dir, profile=profile)
    assert evidence.verdict == "rejected"
    assert evidence.reason and expected_reason in evidence.reason
    assert json.loads(path.read_text(encoding="utf-8"))["verdict"] == "rejected"
    with open_workspace(REPLACEMENTS) as candidate:
        assert not validation.matches_validated_candidate(evidence, candidate, image_id=IMAGE_ID)


def test_missing_regression_is_rejected_before_running_any_checks(prepared, monkeypatch):
    _, evidence_dir = prepared

    def unexpected(*args, **kwargs):
        pytest.fail("No checks should run without a regression test")

    monkeypatch.setattr(validation, "run_candidate", unexpected)
    evidence, _ = validation.validate_candidate({"logic_utils.py": "fixed\n"}, evidence_dir=evidence_dir)
    assert evidence.verdict == "rejected"
    assert evidence.reason == "A new regression test is required."


@pytest.mark.parametrize(("file", "source", "rule"), [
    ("logic_utils.py", "import pathlib\n", "unapproved_import"),
    (REGRESSION_PATH, 'def test_fixture():\n    open("fixture.txt")\n', "restricted_capability"),
    (REGRESSION_PATH, 'from streamlit.testing.v1 import AppTest\nAppTest.from_file("fixture.py")\n',
     "restricted_test_api"),
    (REGRESSION_PATH, "def pytest_fixture_hook(): pass\n", "protected_binding"),
    (REGRESSION_PATH, "import pytest\npytest.main()\n", "restricted_test_api"),
    (REGRESSION_PATH, "def test_fixture(monkeypatch): pass\n", "restricted_test_api"),
    ("logic_utils.py", 'label = "<iframe>"\n', "unsafe_output"),
])
def test_policy_rejects_before_any_candidate_execution(prepared, monkeypatch, file, source, rule):
    _, evidence_dir = prepared

    def unexpected(*args, **kwargs):
        pytest.fail("A proposal policy rejection must happen before running checks")

    monkeypatch.setattr(validation, "run_candidate", unexpected)
    evidence, _ = validation.validate_candidate(REPLACEMENTS | {file: source}, evidence_dir=evidence_dir)
    assert evidence.verdict == "rejected"
    assert evidence.reason == f"proposal_policy.{rule}"
    assert not evidence.checks


def test_runner_diagnostics_redact_recognized_credentials():
    fixture = "ggi_dev_" + "a" * 64
    assert _safe_output(f"fixture output {fixture}\n".encode()) == "fixture output [credential removed]\n"


def test_credential_like_pytest_parameters_keep_distinct_safe_identities():
    prefix = "tests/test_reporting.py::test_credentials"
    credentials = ["ggi_" + character * 64 for character in "ab"]
    cases = [[f"{prefix}[{credential}]", "passed"] for credential in credentials]

    def parse(entries):
        evidence = {"version": 1, "collection_errors": 0, "cases": entries}
        report, _ = _extract_report(b"GGI_PYTEST_EVIDENCE_V1 " + json.dumps(evidence).encode())
        return {case.nodeid for case in report.cases}

    ids = parse(cases)
    assert ids == parse(cases[::-1]) and len(ids) == 2
    assert all(nodeid.startswith(prefix) and all(value not in nodeid for value in credentials) for nodeid in ids)
    with pytest.raises(RunnerError, match="Malformed"):
        parse([cases[0], cases[0]])


def test_policy_allows_updating_an_in_place_game_banner():
    from repair.proposal_policy import check_proposal_files
    from repair.workspaces import read_pinned_game_sources

    pinned = read_pinned_game_sources({"app.py": ""})
    app = pinned["app.py"].replace("st.info(\n", "attempts_banner = st.empty()\nattempts_banner.info(\n", 1)
    assert app != pinned["app.py"]
    check_proposal_files({"app.py": app}, profile=RepairProfile.PLAYER_REPORT, pinned=pinned)


def test_policy_guards_the_approved_app_as_well_as_file_paths():
    from repair.proposal_policy import ProposalPolicyError, check_proposal_files
    from repair.workspaces import read_pinned_game_sources

    pinned = read_pinned_game_sources({"app.py": ""})
    app = pinned["app.py"]
    for source, rule in (
        (app.replace("render_reporting(state, st.session_state.diagnostic_events)", ""), "protected_hooks"),
        (app + '\nst.text(st.session_state["report_code"])\n', "restricted_session_state"),
        (app + '\nst.write("<b>fixture</b>", unsafe_allow_html=True)\n', "unsafe_ui"),
    ):
        with pytest.raises(ProposalPolicyError, match=rf"proposal_policy\.{rule}"):
            check_proposal_files({"app.py": source}, profile=RepairProfile.PLAYER_REPORT, pinned=pinned)


@pytest.mark.parametrize("payload", [
    b"GGI_PYTEST_EVIDENCE_V1 bad-json\n",
    b"GGI_PYTEST_EVIDENCE_V1 {}\nGGI_PYTEST_EVIDENCE_V1 {}\n",
    b'GGI_PYTEST_EVIDENCE_V1 {"version":1,"collection_errors":0,"cases":[["x","passed"],["x","passed"]]}\n',
])
def test_runner_rejects_unparseable_or_duplicate_records(payload):
    with pytest.raises(RunnerError, match="pytest evidence"):
        _extract_report(payload)


def test_reporter_records_real_pytest_outcomes_on_a_dedicated_line(tmp_path):
    (tmp_path / "test_probe.py").write_text("""
import pytest

def test_pass():
    assert True

def test_assertion():
    assert False

def test_other_exception():
    raise RuntimeError

def test_skip():
    pytest.skip("fixture")

@pytest.mark.xfail
def test_xfail():
    assert False
""", encoding="utf-8")
    plugin_dir = Path(__file__).resolve().parents[1] / "sandbox"
    result = subprocess.run(
        [sys.executable, "-B", "-m", "pytest", "-q", "-p", "no:cacheprovider", "-p", "ggi_pytest_evidence"],
        cwd=tmp_path, capture_output=True, timeout=15,
        env={**os.environ, "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1", "PYTHONPATH": str(plugin_dir)},
    )
    assert result.returncode == 1
    report, output = _extract_report(result.stdout)
    assert report.collection_errors == 0
    assert {case.nodeid.split("::")[1]: case.outcome for case in report.cases} == {
        "test_pass": "passed", "test_assertion": "assertion_failure", "test_other_exception": "error",
        "test_skip": "skipped", "test_xfail": "xfail",
    }
    assert b"GGI_PYTEST_EVIDENCE" not in output
