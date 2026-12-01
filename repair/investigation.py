"""Run the opt-in synthetic hint investigation and keep local evidence."""

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Protocol
from uuid import uuid4

from repair.ai_provider import MODEL, Proposal, ProposalError, ProviderError, ProviderReply, parse_proposal
from repair.runner import CheckSet, run_candidate
from repair.validation import ValidationError, validate_candidate
from repair.workspaces import BASELINE_REVISION, CandidateWorkspace, WorkspaceError, open_candidate_workspace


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


SYNTHETIC_HINT_REPORT = HintReport(
    description="Two incorrect guesses got advice that sent me farther from the secret number.",
    expected_behavior="The hint should point toward the secret after either kind of wrong guess.",
    observations=(
        HintObservation("Too High", "Go HIGHER!"),
        HintObservation("Too Low", "Go LOWER!"),
    ),
)


class HintProvider(Protocol):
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


def _supported_report(report: HintReport) -> bool:
    return any(
        item.comparison in _REVERSED and item.displayed_hint == _REVERSED[item.comparison]
        for item in report.observations
    )


def _preflight(baseline: CandidateWorkspace, image_id: str) -> None:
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


def run_investigation(
    report: HintReport, provider: HintProvider, *, evidence_dir: Path = DEFAULT_INVESTIGATION_DIR,
) -> tuple[InvestigationRecord, Path]:
    """Propose and validate a repair for a trusted synthetic demo input."""
    run_id = uuid4().hex
    created_at = datetime.now(timezone.utc).isoformat()
    image_id = os.environ.get("GGI_RUNNER_IMAGE_ID", "").strip()
    status = "configuration_error"
    reason = None
    reply = None
    response_id = None
    proposal = None
    evidence_path = None
    try:
        if not _supported_report(report):
            status = "unsupported"
            reason = "The observations do not show a reversed hint."
        else:
            provider.check_configuration()
            if not image_id:
                raise ValidationError("Set GGI_RUNNER_IMAGE_ID to the step 10 validation image ID.")
            with open_candidate_workspace() as baseline:
                source = (baseline.path / "logic_utils.py").read_bytes().decode("utf-8")
                _preflight(baseline, image_id)
            status = "provider_error"
            reply = provider.propose({
                "report": asdict(report),
                "revision": BASELINE_REVISION,
                "source": {"logic_utils.py": source},
            })
            response_id = reply.response_id
            status = "invalid_proposal"
            proposal = parse_proposal(reply.text)
            if proposal.files is None:
                status = "unsupported"
                reason = "The model declined to propose a repair. See the recorded finding."
            else:
                status = "validation_rejected"
                evidence, evidence_path = validate_candidate(proposal.files, image_id=image_id)
                status = evidence.verdict if evidence.verdict == "validated" else "validation_rejected"
                reason = evidence.reason
    except ProviderError as error:
        reason = str(error)
        response_id = error.response_id
    except (OSError, UnicodeError, WorkspaceError, ValidationError, ProposalError) as error:
        reason = str(error)
    record = InvestigationRecord(
        schema_version=1, run_id=run_id, created_at=created_at, revision=BASELINE_REVISION,
        requested_model=MODEL, image_id=image_id, status=status, reason=reason,
        response_id=response_id, response_model=reply.model if reply else None, proposal=proposal,
        validation_evidence=str(evidence_path) if evidence_path is not None else None,
    )
    return record, _save(record, evidence_dir)
