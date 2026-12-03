"""Run predefined checks in Docker Desktop's local Linux engine."""

import csv
from dataclasses import dataclass, replace
from enum import Enum
from hashlib import sha256
from io import StringIO
import json
import os
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory
from threading import Thread
from time import monotonic
from typing import Literal
import unicodedata
from uuid import uuid4

from repair.proposal_policy import contains_credential, redact_credentials
from repair.workspaces import CandidateWorkspace, REGRESSION_PATH


_ENDPOINT = "npipe:////./pipe/dockerDesktopLinuxEngine"
_IMAGE_ID = re.compile(r"sha256:[0-9a-f]{64}")
_RUN_SECONDS = 60
_OUTPUT_BYTES = 64 * 1024
_COMMAND_SECONDS = 15
_LABEL = "io.ggi.candidate-runner=step09"
_EVIDENCE_PREFIX = b"GGI_PYTEST_EVIDENCE_V1 "
TRUSTED_HINT_PATH = "verification/known_bugs/test_reported_bugs.py"
ORDINARY_TEST_PATHS = (
    "tests/test_app.py",
    "tests/test_developer_inbox.py",
    "tests/test_diagnostics.py",
    "tests/test_diagnostics_app.py",
    "tests/test_game_logic.py",
    "tests/test_game_state.py",
    "tests/test_repair_jobs.py",
    "tests/test_report_history_cli.py",
    "tests/test_reporting.py",
    "tests/test_reporting_app.py",
    "tests/test_storage.py",
)


class CheckSet(Enum):
    ORDINARY = "ordinary"
    TRUSTED_HINT = "trusted_hint"
    REGRESSION = "regression"


class RunnerError(RuntimeError):
    """The runner could not complete an engine operation."""


CheckStatus = Literal["exited", "timed_out", "output_limit", "memory_limit", "infrastructure_error"]


@dataclass(frozen=True)
class CaseReport:
    nodeid: str
    outcome: str


@dataclass(frozen=True)
class PytestReport:
    collection_errors: int
    cases: tuple[CaseReport, ...]


@dataclass(frozen=True)
class CheckResult:
    image_id: str
    status: CheckStatus
    elapsed_seconds: float = 0
    output: str = ""
    exit_code: int | None = None
    reason: str | None = None
    cleanup_container: str | None = None
    report: PytestReport | None = None


@dataclass(frozen=True)
class _Attached:
    output: bytes
    stopped_for: Literal["timed_out", "output_limit"] | None = None


_CHECK_TARGETS = {
    CheckSet.ORDINARY: ORDINARY_TEST_PATHS,
    CheckSet.TRUSTED_HINT: (TRUSTED_HINT_PATH, "-k", "bug_001"),
    CheckSet.REGRESSION: (REGRESSION_PATH,),
}


def _readonly_bind(source: Path, destination: str) -> str:
    # Docker parses the --mount value as CSV, even with shell=False.
    mount = StringIO(newline="")
    csv.writer(mount, lineterminator="").writerow(
        ("type=bind", f"src={source}", f"dst={destination}", "readonly"),
    )
    return mount.getvalue()


def _container_args(name: str, workspace: Path, checks: CheckSet, image_id: str, *,
                    collect_report: bool = False) -> list[str]:
    return [
        "container", "create",
        "--name", name, "--label", _LABEL,
        "--pull", "never", "--restart", "no",
        "--network", "none", "--read-only",
        "--mount", _readonly_bind(workspace, "/candidate"),
        "--tmpfs", "/tmp:rw,nosuid,nodev,noexec,size=64m,mode=1777",
        "--ipc", "none", "--user", "65532:65532",
        "--cap-drop", "ALL", "--security-opt", "no-new-privileges=true",
        "--cpus", "1", "--memory", "768m", "--memory-swap", "768m", "--pids-limit", "64",
        "--ulimit", "core=0:0",
        "--log-driver", "none", "--attach", "stdout", "--attach", "stderr",
        "--workdir", "/candidate", "--env", "HOME=/tmp", "--env", "TMPDIR=/tmp",
        "--env", "PYTEST_DISABLE_PLUGIN_AUTOLOAD=1",
        "--env", "STREAMLIT_BROWSER_GATHER_USAGE_STATS=false",
        "--entrypoint", "/usr/local/bin/python", image_id,
        "-B", "-m", "pytest", "-q", "-p", "no:cacheprovider", "--basetemp=/tmp/pytest",
        *(("-p", "ggi_pytest_evidence") if collect_report else ()),
        *_CHECK_TARGETS[checks],
    ]


def _extract_report(data: bytes) -> tuple[PytestReport, bytes]:
    report_lines, other_lines = [], []
    for line in data.splitlines(keepends=True):
        (report_lines if line.startswith(_EVIDENCE_PREFIX) else other_lines).append(line)
    if len(report_lines) != 1:
        raise RunnerError("Expected exactly one structured pytest evidence record.")
    try:
        raw = json.loads(report_lines[0][len(_EVIDENCE_PREFIX):])
        if not isinstance(raw, dict) or set(raw) != {"version", "collection_errors", "cases"}:
            raise ValueError
        errors, cases = raw["collection_errors"], raw["cases"]
        if type(raw["version"]) is not int or raw["version"] != 1 or type(errors) is not int or errors < 0:
            raise ValueError
        if not isinstance(cases, list):
            raise ValueError
        seen = set()
        parsed = []
        for case in cases:
            if not isinstance(case, list) or len(case) != 2:
                raise ValueError
            nodeid, outcome = case
            if not isinstance(nodeid, str) or not nodeid:
                raise ValueError
            if contains_credential(nodeid):
                # Pytest includes parameter values in IDs. Keep distinct cases
                # comparable across runs without recording those values.
                fingerprint = sha256(nodeid.encode("utf-8", errors="surrogatepass")).hexdigest()
                nodeid = f"{redact_credentials(nodeid)}#{fingerprint}"
            if nodeid in seen:
                raise ValueError
            if not isinstance(outcome, str) or outcome not in {"passed", "assertion_failure", "skipped", "xfail", "error"}:
                raise ValueError
            seen.add(nodeid)
            parsed.append(CaseReport(nodeid, outcome))
    except (ValueError, RecursionError):
        raise RunnerError("Malformed structured pytest evidence.") from None
    return PytestReport(errors, tuple(parsed)), b"".join(other_lines)


def _safe_output(data: bytes) -> str:
    decoded = redact_credentials(data.decode("utf-8", errors="replace")).replace("\r\n", "\n")
    escaped = "".join(
        ascii(char)[1:-1] if char not in "\t\n" and unicodedata.category(char).startswith("C") else char
        for char in decoded
    )
    return escaped.encode("utf-8")[:_OUTPUT_BYTES].decode("utf-8", errors="ignore")


class _Docker:
    def __init__(self, config: str):
        self.command = ["docker", "--config", config, "--host", _ENDPOINT]
        # An empty client config also prevents Docker from injecting proxy settings
        # from the developer's normal config.json into the container.
        self.env = {key: value for key, value in os.environ.items()
                    if not key.upper().startswith("DOCKER_") and key.upper() != "OPENAI_API_KEY"}

    def call(self, *args: str, input_data: bytes | None = None) -> bytes:
        try:
            completed = subprocess.run(
                [*self.command, *args], env=self.env, input=input_data,
                stdin=subprocess.DEVNULL if input_data is None else None,
                capture_output=True, check=True, timeout=_COMMAND_SECONDS,
            )
        except subprocess.CalledProcessError as error:
            detail = _safe_output((error.stderr or b"")[:2048]).strip()
            raise RunnerError(detail or f"Docker {args[0]} failed.") from None
        except subprocess.TimeoutExpired:
            raise RunnerError(f"Docker {args[0]} timed out.") from None
        except OSError:
            raise RunnerError("Could not start the Docker CLI.") from None
        return completed.stdout

    def attach(self, name: str) -> _Attached:
        return _capture(
            [*self.command, "container", "start", "--attach", name],
            self.env,
        )


def _capture(command: list[str], env: dict[str, str]) -> _Attached:
    deadline = monotonic() + _RUN_SECONDS
    data = bytearray()
    overflow = False
    read_error = False
    try:
        process = subprocess.Popen(
            command, env=env, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        )
    except OSError:
        raise RunnerError("Could not attach to the Docker container.") from None
    with process:
        pipe = process.stdout
        assert pipe is not None

        def read_output() -> None:
            nonlocal overflow, read_error
            try:
                while chunk := pipe.read1(4096):
                    remaining = _OUTPUT_BYTES - len(data)
                    data.extend(chunk[:remaining])
                    if len(chunk) > remaining:
                        overflow = True
                        break
            except OSError:
                read_error = True

        reader = Thread(target=read_output, daemon=True)
        reader.start()
        try:
            while reader.is_alive():
                remaining = deadline - monotonic()
                if remaining <= 0:
                    return _Attached(bytes(data), "timed_out")
                reader.join(min(remaining, 0.05))
            if overflow:
                return _Attached(bytes(data), "output_limit")
            if read_error:
                raise RunnerError("Could not read Docker test output.")
            try:
                process.wait(timeout=max(0, deadline - monotonic()))
            except subprocess.TimeoutExpired:
                return _Attached(bytes(data), "timed_out")
            return _Attached(bytes(data))
        finally:
            if process.poll() is None:
                process.kill()
            # The reader can be blocked until the local CLI closes its pipe.
            reader.join()


def _run_container(docker: _Docker, workspace: Path, checks: CheckSet, image_id: str, *,
                   collect_report: bool = False) -> CheckResult:
    name = "ggi-candidate-" + uuid4().hex
    cleanup_error = None
    output = ""
    try:
        try:
            docker.call(*_container_args(name, workspace, checks, image_id, collect_report=collect_report))
            attached = docker.attach(name)
            output = _safe_output(attached.output)
            if attached.stopped_for == "timed_out":
                result = CheckResult(image_id, "timed_out", output=output,
                                     reason=f"Candidate exceeded {_RUN_SECONDS} seconds.")
            elif attached.stopped_for == "output_limit":
                result = CheckResult(image_id, "output_limit", output=output,
                                     reason="Candidate exceeded the 64 KiB output limit.")
            else:
                state = json.loads(docker.call("container", "inspect", "--format", "{{json .State}}", name))
                if not isinstance(state, dict):
                    raise RunnerError("Docker returned invalid test-process state.")
                if state.get("OOMKilled"):
                    result = CheckResult(image_id, "memory_limit", output=output,
                                         reason="Docker stopped the candidate at its memory limit.")
                elif state.get("Status") != "exited" or state.get("Error") or type(state.get("ExitCode")) is not int:
                    raise RunnerError("Docker did not report a completed test process.")
                else:
                    report = None
                    if collect_report:
                        report, logs = _extract_report(attached.output)
                        output = _safe_output(logs)
                    result = CheckResult(image_id, "exited", output=output, exit_code=state["ExitCode"], report=report)
        except (RunnerError, ValueError) as error:
            result = CheckResult(image_id, "infrastructure_error", output=output, reason=str(error))
        finally:
            # The engine may already have created it even if the client failed.
            try:
                docker.call("container", "rm", "--force", "--volumes", name)
            except RunnerError as error:
                if "no such container" not in str(error).lower():
                    cleanup_error = str(error)
    except KeyboardInterrupt:
        if cleanup_error:
            raise RunnerError(f"Cancelled. Could not remove container {name}: {cleanup_error}") from None
        raise
    if cleanup_error:
        reason = f"Could not remove container {name}: {cleanup_error}"
        if result.reason:
            reason = f"{result.reason} {reason}"
        return replace(result, status="infrastructure_error", reason=reason, cleanup_container=name, exit_code=None)
    return result


def run_candidate(workspace: CandidateWorkspace, checks: CheckSet, *, collect_report: bool = False,
                  image_id: str | None = None) -> CheckResult:
    """Run the selected check set against an approved disposable workspace."""
    started = monotonic()
    image_id = os.environ.get("GGI_RUNNER_IMAGE_ID", "").strip() if image_id is None else image_id
    if _IMAGE_ID.fullmatch(image_id) is None:
        return CheckResult("", "infrastructure_error", reason="Set GGI_RUNNER_IMAGE_ID to a full local Docker image ID.")
    if not isinstance(checks, CheckSet):
        raise ValueError("Select a predefined candidate check set.")
    try:
        path = workspace.path.resolve(strict=True)
        if not path.is_dir():
            raise RunnerError("Candidate workspace is not a directory.")
        with TemporaryDirectory(prefix="ggi-docker-config-") as config:
            docker = _Docker(config)
            info = docker.call("info", "--format", "{{.OSType}} {{.MemoryLimit}} {{.SwapLimit}} {{.CPUCfsQuota}} {{.PidsLimit}}")
            if info.split() != [b"linux", b"true", b"true", b"true", b"true"]:
                raise RunnerError("The local Linux engine must support memory, swap, CPU, and process limits.")
            identity = docker.call("image", "inspect", "--format", "{{.Id}} {{.Os}}", image_id)
            if identity.split() != [image_id.encode("ascii"), b"linux"]:
                raise RunnerError("The configured runtime image must be the pinned local Linux image.")
            result = _run_container(docker, path, checks, image_id, collect_report=collect_report)
    except (OSError, RunnerError) as error:
        result = CheckResult(image_id, "infrastructure_error", reason=str(error))
    return replace(result, elapsed_seconds=monotonic() - started)
