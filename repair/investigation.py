"""Generate, validate, and record one AI repair attempt."""

from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Protocol
from uuid import uuid4

from repair.ai_provider import DECLINE_CATEGORIES, MODEL, Proposal, ProposalError, ProviderError, ProviderReply, parse_proposal
from repair.diagnostics import GAME_SOURCE_FILES
from repair.profiles import RepairProfile
from repair.proposal_policy import contains_credential
from repair.queue_log import queue_event
from repair.runner import CheckSet, run_candidate
from repair.validation import DEFAULT_EVIDENCE_DIR, ValidationError, ValidationEvidence, validate_candidate
from repair.workspaces import BASELINE_REVISION, REGRESSION_PATH, CandidateWorkspace, WorkspaceError, open_candidate_workspace


DEFAULT_INVESTIGATION_DIR = Path(__file__).resolve().parents[1] / ".local" / "ai-investigations"
_REVERSED = {"Too High": "Go HIGHER!", "Too Low": "Go LOWER!"}


@dataclass(frozen=True)
class HintObservation:
    comparison: str
    displayed_hint: str


@dataclass(frozen=True)
class HintReport:
    description: str
    expected_behavior: str
    observations: tuple[HintObservation, ...]


@dataclass(frozen=True)
class GameReport:
    description: str
    expected_behavior: str
    observations: dict


SYNTHETIC_HINT_REPORT = HintReport(
    description="Two incorrect guesses got advice that sent me farther from the secret number.",
    expected_behavior="The hint should point toward the secret after either kind of wrong guess.",
    observations=(
        HintObservation("Too High", "Go HIGHER!"),
        HintObservation("Too Low", "Go LOWER!"),
    ),
)


class RepairProvider(Protocol):
    def check_configuration(self) -> None: ...
    def propose(self, inputs: dict[str, object]) -> ProviderReply: ...


@dataclass(frozen=True)
class InvestigationRecord:
    schema_version: int
    run_id: str
    created_at: str
    revision: str
    requested_model: str
    image_id: str
    status: str
    reason: str | None = None
    response_id: str | None = None
    response_model: str | None = None
    proposal: Proposal | None = None
    validation_evidence: str | None = None
    candidate_digest: str | None = None


def _supports_hint_report(report: HintReport) -> bool:
    return any(
        item.comparison in _REVERSED and item.displayed_hint == _REVERSED[item.comparison]
        for item in report.observations
    )


def _preflight_hint_baseline(baseline: CandidateWorkspace, image_id: str) -> None:
    # A healthy engine alone cannot tell us whether the image has the reporter
    # or whether the read-only workspace can actually be mounted.
    result = run_candidate(baseline, CheckSet.TRUSTED_HINT, collect_report=True, image_id=image_id)
    report = result.report
    if result.status != "exited" or report is None:
        raise ValidationError(result.reason or "Docker runner did not return hint check evidence.")
    if (result.image_id != image_id or result.exit_code != 1 or report.collection_errors
            or len(report.cases) != 2 or any(case.outcome != "assertion_failure" for case in report.cases)):
        raise ValidationError("The Docker runner did not reproduce both known hint failures.")


def _save(record: InvestigationRecord, directory: Path) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{record.run_id}.json"
    temporary = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=directory, delete=False) as stream:
            temporary = Path(stream.name)
            json.dump(asdict(record), stream, indent=2)
            stream.write("\n")
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return path


def _log_validation(progress: Callable[..., None], evidence: ValidationEvidence) -> None:
    if evidence.verdict == "validated":
        progress("worker.ai_validation", result="validated")
        return
    reason = evidence.reason or ""
    if reason.startswith("proposal_policy."):
        progress("worker.investigation_failed", result="rejected", reason="proposal_policy")
        return
    label, _, detail = reason.partition(": ")
    check = evidence.checks.get(label)
    if check is None:
        progress("worker.investigation_failed", result="rejected", reason="validation_checks_failed")
        return
    if detail == "Malformed structured pytest evidence.":
        summary = "malformed_test_evidence"
    elif check.status != "exited":
        summary = check.status
    else:
        summary = "unexpected_test_result"
    progress("worker.investigation_failed", result="rejected", check=label, reason=summary)


def _generation_failure_reason(status: str, reason: str | None) -> str:
    detail = reason or ""
    if detail.startswith("proposal_policy."):
        return "proposal_policy"
    if status == "invalid_proposal":
        return "invalid_response"
    if "(HTTP 429)" in detail:
        return "provider_http_429"
    if detail.startswith("The OpenAI request timed out."):
        return "provider_timeout"
    if detail == "OpenAI refused to propose a repair.":
        return "provider_refusal"
    return "provider_error"


def run_investigation(
    report: HintReport | GameReport, provider: RepairProvider, *, evidence_dir: Path = DEFAULT_INVESTIGATION_DIR,
    validation_dir: Path | None = None, before_request: Callable[[], bool] | None = None,
    progress: Callable[..., None] = queue_event,
) -> tuple[InvestigationRecord, Path]:
    """Propose and validate a repair for a player report or the standalone hint demo."""
    run_id = uuid4().hex
    created_at = datetime.now(timezone.utc).isoformat()
    image_id = os.environ.get("GGI_RUNNER_IMAGE_ID", "").strip()
    status = "configuration_error"
    reason = None
    reply = None
    response_id = None
    proposal = None
    evidence = None
    evidence_path = None
    candidate_digest = None
    player_report = isinstance(report, GameReport)
    profile = RepairProfile.PLAYER_REPORT if player_report else RepairProfile.HINT_DEMO
    try:
        if isinstance(report, HintReport) and not _supports_hint_report(report):
            status = "unsupported"
            reason = "The observations do not show a reversed hint."
        else:
            provider.check_configuration()
            if not image_id:
                raise ValidationError("Set GGI_RUNNER_IMAGE_ID to the candidate runner image ID.")
            with open_candidate_workspace(profile=profile) as baseline:
                paths = GAME_SOURCE_FILES if player_report else ("logic_utils.py",)
                source = {path: (baseline.path / path).read_bytes().decode("utf-8") for path in paths}
                if player_report:
                    result = run_candidate(baseline, CheckSet.ORDINARY, image_id=image_id)
                    if result.status != "exited" or result.exit_code != 0 or result.image_id != image_id:
                        raise ValidationError(result.reason or "The original game did not pass its preflight checks.")
                else:
                    _preflight_hint_baseline(baseline, image_id)
            inputs = {"report": asdict(report), "revision": BASELINE_REVISION, "source": source}
            if contains_credential(json.dumps(inputs, ensure_ascii=False)):
                reason = "proposal_policy.credential"
            elif before_request is not None and not before_request():
                status = "claim_lost"
                reason = "The worker no longer owns the report."
            else:
                status = "provider_error"
                observations = report.observations.get("recent_guesses", ()) if player_report else report.observations
                observation_count = len(observations) if isinstance(observations, (list, tuple)) else 0
                progress("worker.ai_request", model=MODEL, profile=profile.name.lower(),
                         observations=observation_count, source_files=list(source))
                reply = provider.propose(inputs)
                response_id = reply.response_id
                status = "invalid_proposal"
                proposal = parse_proposal(reply.text, profile=profile)
                if proposal.files is None:
                    status = "unsupported"
                    reason = "The model declined to propose a repair. See the recorded finding."
                    category = proposal.finding if proposal.finding in DECLINE_CATEGORIES else "unspecified"
                    progress("worker.ai_decision", decision="unsupported", category=category)
                else:
                    status = "validation_rejected"
                    progress("worker.ai_decision", decision="proposed",
                             changed_files=[name for name in source
                                            if name in proposal.files and proposal.files[name] != source[name]],
                             regression_test=REGRESSION_PATH in proposal.files)
                    evidence, evidence_path = validate_candidate(
                        proposal.files, image_id=image_id, profile=profile,
                        evidence_dir=DEFAULT_EVIDENCE_DIR if validation_dir is None else validation_dir,
                    )
                    status = evidence.verdict if evidence.verdict == "validated" else "validation_rejected"
                    if status == "validated":
                        candidate_digest = evidence.candidate_digest
                    else:
                        proposal = None
                    reason = evidence.reason
    except ProviderError as error:
        reason = str(error)
        response_id = error.response_id
    except (OSError, UnicodeError, WorkspaceError, ValidationError, ProposalError) as error:
        reason = str(error)
    if status in ("provider_error", "invalid_proposal"):
        progress("worker.ai_decision", decision=status, reason=_generation_failure_reason(status, reason))
    elif evidence is not None:
        _log_validation(progress, evidence)
    elif status == "validation_rejected":
        proposal = None
        progress("worker.investigation_failed", result="rejected", reason="validation_error")
    record = InvestigationRecord(
        schema_version=profile.value, run_id=run_id, created_at=created_at, revision=BASELINE_REVISION,
        requested_model=MODEL, image_id=image_id, status=status, reason=reason,
        response_id=response_id, response_model=reply.model if reply else None, proposal=proposal,
        validation_evidence=str(evidence_path) if evidence_path is not None else None,
        candidate_digest=candidate_digest,
    )
    return record, _save(record, evidence_dir)
