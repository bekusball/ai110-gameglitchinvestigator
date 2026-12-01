"""Validate an exact candidate against the pinned reversed-hint baseline."""

from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import stat
from tempfile import NamedTemporaryFile
from uuid import uuid4

from repair.runner import CheckResult, CheckSet, ORDINARY_TEST_PATHS, TRUSTED_HINT_PATH, run_candidate
from repair.workspaces import BASELINE_REVISION, REGRESSION_PATH, CandidateWorkspace, WorkspaceError, open_candidate_workspace


DEFAULT_EVIDENCE_DIR = Path(__file__).resolve().parents[1] / ".local" / "validation"
_ORDINARY_COUNT = 190
_HINT_TEST = f"{TRUSTED_HINT_PATH}::test_bug_001_hint_points_toward_secret"
_HINT_IDS = {f"{_HINT_TEST}[91-90-HIGHER]", f"{_HINT_TEST}[50-90-LOWER]"}
_TEST_INPUTS = {
    "ordinary": ORDINARY_TEST_PATHS,
    "trusted_hint": (TRUSTED_HINT_PATH,),
    "regression": (REGRESSION_PATH,),
}


class ValidationError(ValueError):
    """The candidate could not meet the validation policy."""


@dataclass(frozen=True)
class ValidationEvidence:
    schema_version: int
    run_id: str
    created_at: str
    revision: str
    image_id: str
    verdict: str
    reason: str | None
    baseline_digest: str | None
    candidate_digest: str | None
    test_digests: dict[str, str]
    checks: dict[str, CheckResult]


def _check_cases(result: CheckResult, *, expected_exit: int) -> dict[str, str]:
    if result.status != "exited":
        raise ValidationError(result.reason or f"Runner returned {result.status}.")
    report = result.report
    if report is None:
        raise ValidationError("Structured test evidence is missing.")
    if report.collection_errors or not report.cases:
        raise ValidationError("Test collection failed or selected no runnable cases.")
    cases = {}
    for case in report.cases:
        if case.nodeid in cases:
            raise ValidationError("Test evidence contains duplicate cases.")
        if case.outcome not in {"passed", "assertion_failure"}:
            raise ValidationError("Test evidence contains a skip, xfail, or execution error.")
        cases[case.nodeid] = case.outcome
    actual_exit = 1 if "assertion_failure" in cases.values() else 0
    if actual_exit != expected_exit or result.exit_code != expected_exit:
        raise ValidationError(f"Expected test exit {expected_exit}, observed {result.exit_code} with the recorded outcomes.")
    return cases


def _verify_pair(check: CheckSet, baseline: dict[str, str], candidate: dict[str, str]) -> None:
    if baseline.keys() != candidate.keys():
        raise ValidationError("The baseline and candidate collected different test IDs.")
    paths = {nodeid.partition("::")[0] for nodeid in baseline}
    if check is CheckSet.ORDINARY:
        if len(baseline) != _ORDINARY_COUNT or paths != set(ORDINARY_TEST_PATHS):
            raise ValidationError("The ordinary suite did not run all 190 approved game and reporting checks.")
    elif check is CheckSet.TRUSTED_HINT:
        if baseline.keys() != _HINT_IDS or set(baseline.values()) != {"assertion_failure"}:
            raise ValidationError("Both trusted reversed-hint cases must fail by assertion on the baseline.")
    elif paths != {REGRESSION_PATH}:
        raise ValidationError("The regression test must come from the approved candidate regression file.")


def _reject_link(path: Path, *, regular: bool) -> None:
    info = path.lstat()
    is_expected_type = stat.S_ISREG(info.st_mode) if regular else stat.S_ISDIR(info.st_mode)
    if not is_expected_type or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValidationError("Workspace contains a link or special file.")


def _digest_files(root: Path, paths: Iterable[str]) -> str:
    digest = sha256()
    for name in sorted(paths):
        entry = root / name
        _reject_link(entry, regular=True)
        content = entry.read_bytes()
        name_bytes = name.encode("utf-8")
        digest.update(len(name_bytes).to_bytes(8, "big"))
        digest.update(name_bytes)
        digest.update(len(content).to_bytes(8, "big"))
        digest.update(content)
    return digest.hexdigest()


def workspace_digest(root: Path) -> str:
    """Fingerprint all regular files and their relative paths in an exported workspace."""
    def raise_walk_error(error: OSError) -> None:
        raise error

    _reject_link(root, regular=False)
    files = []
    for parent, directories, names in root.walk(on_error=raise_walk_error):
        for directory in directories:
            _reject_link(parent / directory, regular=False)
        files.extend((parent / name).relative_to(root).as_posix() for name in names)
    return _digest_files(root, files)


def matches_validated_candidate(evidence: ValidationEvidence, workspace: CandidateWorkspace, *, image_id: str) -> bool:
    """Check a rebuilt artifact against a host-owned validation record."""
    if (evidence.verdict != "validated" or evidence.schema_version not in (1, 2)
            or evidence.revision != workspace.revision or evidence.image_id != image_id):
        return False
    try:
        return evidence.candidate_digest == workspace_digest(workspace.path)
    except (OSError, ValidationError):
        return False


def _run_check(workspace: CandidateWorkspace, check: CheckSet, side: str, image_id: str,
               checks: dict[str, CheckResult]) -> dict[str, str]:
    label = f"{side}.{check.value}"
    result = run_candidate(workspace, check, collect_report=True, image_id=image_id)
    checks[label] = result
    if result.status == "exited" and result.image_id != image_id:
        raise ValidationError(f"{label}: the runner image changed during validation.")
    try:
        return _check_cases(result, expected_exit=int(side == "baseline" and check is not CheckSet.ORDINARY))
    except ValidationError as error:
        raise ValidationError(f"{label}: {error}") from error


def _save(evidence: ValidationEvidence, directory: Path) -> Path:
    temporary = None
    try:
        directory.mkdir(parents=True, exist_ok=True)
        target = directory / f"{evidence.run_id}.json"
        with NamedTemporaryFile(dir=directory, mode="w", encoding="utf-8", delete=False) as stream:
            temporary = Path(stream.name)
            json.dump(asdict(evidence), stream, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        temporary.replace(target)
    except OSError as error:
        raise ValidationError("Could not persist the host validation record.") from error
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return target


def validate_candidate(
    replacements: Mapping[str, str], *, evidence_dir: Path = DEFAULT_EVIDENCE_DIR, image_id: str | None = None,
    general: bool = False,
) -> tuple[ValidationEvidence, Path]:
    """Run the BUG-001 gate and record the verdict outside the workspaces."""
    created_at = datetime.now(timezone.utc).isoformat()
    run_id = uuid4().hex
    image_id = os.environ.get("GGI_RUNNER_IMAGE_ID", "").strip() if image_id is None else image_id
    checks = {}
    test_digests = {}
    baseline_digest = candidate_digest = reason = None
    inputs = {name: paths for name, paths in _TEST_INPUTS.items() if not general or name != "trusted_hint"}
    check_sets = (CheckSet.ORDINARY, CheckSet.REGRESSION) if general else tuple(CheckSet)
    try:
        if not isinstance(replacements, Mapping):
            raise ValidationError("Candidate replacements must be supplied as a mapping.")
        edits = dict(replacements)
        regression = edits.get(REGRESSION_PATH)
        if not isinstance(regression, str) or not regression.strip():
            raise ValidationError("A new regression test is required.")
        options = {"stable_widgets": True} if general else {}
        with (
            open_candidate_workspace({REGRESSION_PATH: regression}, **options) as baseline,
            open_candidate_workspace(edits, **options) as candidate,
        ):
            if baseline.revision != BASELINE_REVISION or candidate.revision != BASELINE_REVISION:
                raise ValidationError("Both workspaces must use the pinned baseline revision.")
            baseline_digest = workspace_digest(baseline.path)
            candidate_digest = workspace_digest(candidate.path)
            test_digests = {name: _digest_files(baseline.path, paths) for name, paths in inputs.items()}
            if any(test_digests[name] != _digest_files(candidate.path, paths) for name, paths in inputs.items()):
                raise ValidationError("The baseline and candidate must use identical tests.")
            for check in check_sets:
                original = _run_check(baseline, check, "baseline", image_id, checks)
                repaired = _run_check(candidate, check, "candidate", image_id, checks)
                _verify_pair(check, original, repaired)
            if baseline_digest != workspace_digest(baseline.path) or candidate_digest != workspace_digest(candidate.path):
                raise ValidationError("A workspace changed while tests were running.")
    except (OSError, WorkspaceError, ValidationError) as error:
        reason = str(error)
    evidence = ValidationEvidence(
        schema_version=2 if general else 1, run_id=run_id, created_at=created_at, revision=BASELINE_REVISION, image_id=image_id,
        verdict="validated" if reason is None else "rejected", reason=reason,
        baseline_digest=baseline_digest, candidate_digest=candidate_digest, test_digests=test_digests, checks=checks,
    )
    return evidence, _save(evidence, evidence_dir)
