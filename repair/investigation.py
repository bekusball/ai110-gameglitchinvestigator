"""Run the opt-in synthetic hint investigation and keep local evidence."""

from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Protocol
from uuid import uuid4

from repair.diagnostics import GAME_SOURCE_FILES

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
    candidate_digest: str | None = None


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
    report: HintReport | GameReport, provider: HintProvider, *, evidence_dir: Path = DEFAULT_INVESTIGATION_DIR,
    validation_dir: Path | None = None, before_request: Callable[[], bool] | None = None,
) -> tuple[InvestigationRecord, Path]:
    """Propose and validate a repair from bounded, trusted hint observations."""
    run_id = uuid4().hex
    created_at = datetime.now(timezone.utc).isoformat()
    image_id = os.environ.get("GGI_RUNNER_IMAGE_ID", "").strip()
    status = "configuration_error"
    reason = None
    reply = None
    response_id = None
    proposal = None
    evidence_path = None
    candidate_digest = None
    general = isinstance(report, GameReport)
    try:
        if isinstance(report, HintReport) and not _supported_report(report):
            status = "unsupported"
            reason = "The observations do not show a reversed hint."
        else:
            provider.check_configuration()
            if not image_id:
                raise ValidationError("Set GGI_RUNNER_IMAGE_ID to the step 10 validation image ID.")
            workspace_options = {"stable_widgets": True} if general else {}
            with open_candidate_workspace(**workspace_options) as baseline:
                paths = GAME_SOURCE_FILES if general else ("logic_utils.py",)
                source = {path: (baseline.path / path).read_bytes().decode("utf-8") for path in paths}
                if general:
                    result = run_candidate(baseline, CheckSet.ORDINARY, image_id=image_id)
                    if result.status != "exited" or result.exit_code != 0 or result.image_id != image_id:
                        raise ValidationError(result.reason or "The original game did not pass its preflight checks.")
                else:
                    _preflight(baseline, image_id)
            if before_request is not None and not before_request():
                status = "claim_lost"
                reason = "The worker no longer owns the report."
            else:
                status = "provider_error"
                reply = provider.propose({
                    "report": asdict(report),
                    "revision": BASELINE_REVISION,
                    "source": source,
                })
                response_id = reply.response_id
                status = "invalid_proposal"
                proposal = parse_proposal(reply.text, general=general)
                if proposal.files is None:
                    status = "unsupported"
                    reason = "The model declined to propose a repair. See the recorded finding."
                else:
                    status = "validation_rejected"
                    options = {} if validation_dir is None else {"evidence_dir": validation_dir}
                    if general:
                        options["general"] = True
                    evidence, evidence_path = validate_candidate(proposal.files, image_id=image_id, **options)
                    status = evidence.verdict if evidence.verdict == "validated" else "validation_rejected"
                    if status == "validated":
                        candidate_digest = evidence.candidate_digest
                    reason = evidence.reason
    except ProviderError as error:
        reason = str(error)
        response_id = error.response_id
    except (OSError, UnicodeError, WorkspaceError, ValidationError, ProposalError) as error:
        reason = str(error)
    record = InvestigationRecord(
        schema_version=2 if general else 1, run_id=run_id, created_at=created_at, revision=BASELINE_REVISION,
        requested_model=MODEL, image_id=image_id, status=status, reason=reason,
        response_id=response_id, response_model=reply.model if reply else None, proposal=proposal,
        validation_evidence=str(evidence_path) if evidence_path is not None else None,
        candidate_digest=candidate_digest,
    )
    return record, _save(record, evidence_dir)
