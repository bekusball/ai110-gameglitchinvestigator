"""Serve a validated demo candidate through a private local gateway."""

from base64 import b64encode
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
from errno import EADDRINUSE
from http.client import HTTPConnection, HTTPException
import json
import os
from pathlib import Path
import re
from secrets import token_urlsafe
from shutil import rmtree
import socket
import stat
from tempfile import TemporaryDirectory, gettempdir
from time import monotonic, sleep, time
from uuid import uuid4

from repair.ai_provider import ProposalError, _unique_object, parse_proposal
from repair.profiles import RepairProfile
from repair.proposal_policy import ProposalPolicyError, check_proposal_files
from repair.runner import RunnerError, _Docker, _IMAGE_ID, _readonly_bind
from repair.validation import ValidationError, required_check_exits, workspace_digest
from repair.workspaces import BASELINE_REVISION, WorkspaceError, open_candidate_workspace, read_pinned_game_sources


DEFAULT_LOCAL_ROOT = Path(__file__).resolve().parents[1] / ".local"
PREVIEW_PORT = 8765
PREVIEW_URL = f"http://localhost:{PREVIEW_PORT}"
PREVIEW_USER = "preview"
_LABEL = "io.ggi.preview=step12"
_RUN_ID = re.compile(r"[0-9a-f]{32}")
_DIGEST = re.compile(r"[0-9a-f]{64}")
_BCRYPT = re.compile(rb"\$2[aby]\$\d{2}\$[./A-Za-z0-9]{53}")
_MAX_RECORD_BYTES = 2 * 1024 * 1024
_SCRATCH = "/tmp:rw,nosuid,nodev,noexec,size=64m,mode=1777"


class PreviewError(RuntimeError):
    """The preview could not safely start or stop."""


@dataclass(frozen=True)
class ValidatedArtifact:
    revision: str
    image_id: str
    digest: str
    files: dict[str, str]
    checks: dict[str, dict]
    profile: RepairProfile


@dataclass(frozen=True)
class PreviewSession:
    url: str
    username: str
    password: str = field(repr=False)

    def healthy(self) -> bool:
        return _authenticated_health(_authorization(self.password))

    def wait(self) -> None:
        """Keep the foreground session open until interruption or repeated health failures."""
        failures = 0
        while failures < 3:
            sleep(5)
            failures = 0 if self.healthy() else failures + 1
        raise PreviewError("The game stopped responding. The preview has closed.")


def _read_record(path: Path) -> dict:
    try:
        metadata = path.lstat()
        if (path.resolve(strict=True) != path or not stat.S_ISREG(metadata.st_mode)
                or getattr(metadata, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            raise ValueError
        with path.open("rb") as stream:
            raw = stream.read(_MAX_RECORD_BYTES + 1)
        if len(raw) > _MAX_RECORD_BYTES:
            raise ValueError
        record = json.loads(raw, object_pairs_hook=_unique_object)
        if (not isinstance(record, dict) or type(record.get("schema_version")) is not int
                or record["schema_version"] not in tuple(RepairProfile)):
            raise ValueError
    except (OSError, ValueError, RecursionError):
        raise PreviewError(f"Could not read local {path.parent.name} evidence for {path.stem}.") from None
    return record


def load_validated_artifact(
    run_id: str, *, local_root: Path = DEFAULT_LOCAL_ROOT, checkpoint: Callable[[], None] | None = None,
) -> ValidatedArtifact:
    """Load the pinned source identity and replacements from the linked local records."""
    if _RUN_ID.fullmatch(run_id) is None:
        raise PreviewError("Use the 32-character ID of a saved investigation.")
    local_root = local_root.absolute()
    investigation = _read_record(local_root / "ai-investigations" / f"{run_id}.json")
    if investigation.get("run_id") != run_id or investigation.get("status") != "validated":
        raise PreviewError("The investigation must have reached a validated result.")
    profile = RepairProfile(investigation["schema_version"])
    if investigation.get("revision") != BASELINE_REVISION:
        raise PreviewError("The investigation does not use the pinned game revision.")
    image_id = investigation.get("image_id")
    if not isinstance(image_id, str) or _IMAGE_ID.fullmatch(image_id) is None:
        raise PreviewError("The investigation is missing the exact validated image ID.")

    link = investigation.get("validation_evidence")
    validation_path = Path(link) if isinstance(link, str) else Path()
    if (_RUN_ID.fullmatch(validation_path.stem) is None
            or validation_path != local_root / "validation" / f"{validation_path.stem}.json"):
        raise PreviewError("The investigation must link to a local validation record.")
    validation = _read_record(validation_path)
    if (validation["schema_version"] != investigation["schema_version"]
            or validation.get("run_id") != validation_path.stem or validation.get("verdict") != "validated"
            or validation.get("revision") != BASELINE_REVISION or validation.get("image_id") != image_id):
        raise PreviewError("The investigation needs matching successful validation evidence.")
    checks = validation.get("checks")
    expected_exits = required_check_exits(profile)
    if not isinstance(checks, dict) or checks.keys() != expected_exits.keys() or any(
        not isinstance(checks[name], dict) or checks[name].get("status") != "exited"
        or checks[name].get("image_id") != image_id or type(checks[name].get("exit_code")) is not int
        or checks[name]["exit_code"] != exit_code
        for name, exit_code in expected_exits.items()
    ):
        raise PreviewError("The validation record is missing the required test results.")
    digest = validation.get("candidate_digest")
    if not isinstance(digest, str) or _DIGEST.fullmatch(digest) is None:
        raise PreviewError("The validation record is missing the candidate digest.")
    if profile is RepairProfile.PLAYER_REPORT and investigation.get("candidate_digest") != digest:
        raise PreviewError("The investigation and validation candidate digests differ.")
    proposal = investigation.get("proposal")
    if not isinstance(proposal, dict) or proposal.keys() != {"finding", "files"}:
        raise PreviewError("The investigation is missing its saved candidate files.")
    try:
        files = parse_proposal(json.dumps({"disposition": "supported", **proposal}, ensure_ascii=False),
                               profile=profile).files
    except (ProposalError, RecursionError):
        raise PreviewError("The saved candidate files do not meet the proposal contract.") from None
    assert files is not None
    try:
        check_proposal_files(files, profile=profile, pinned=read_pinned_game_sources(files, checkpoint=checkpoint))
    except ProposalPolicyError as error:
        raise PreviewError(f"The saved candidate is blocked by the proposal policy ({error}).") from None
    except (WorkspaceError, UnicodeError):
        raise PreviewError("Could not read the pinned game source for the proposal policy.") from None
    return ValidatedArtifact(BASELINE_REVISION, image_id, digest, files, checks, profile)


def _check_engine(docker: _Docker, candidate_image: str, gateway_image: str) -> None:
    info = docker.call(
        "info", "--format", "{{.OSType}} {{.MemoryLimit}} {{.SwapLimit}} {{.CPUCfsQuota}} {{.PidsLimit}}",
    )
    if info.split() != [b"linux", b"true", b"true", b"true", b"true"]:
        raise PreviewError("The local Linux engine must support memory, swap, CPU, and process limits.")
    version = docker.call("version", "--format", "{{.Server.Version}}").strip()
    major = re.match(rb"([0-9]+)\.", version)
    if major is None or int(major[1]) < 28:
        raise PreviewError("The preview requires Docker Engine 28 or later for loopback-only publishing.")
    for image_id in (candidate_image, gateway_image):
        identity = docker.call("image", "inspect", "--format", "{{.Id}} {{.Os}}", image_id)
        if identity.split() != [image_id.encode("ascii"), b"linux"]:
            raise PreviewError(f"Expected the exact local Linux image {image_id}.")


def _gateway_config(candidate: str, hashed_password: str) -> str:
    return f"""\
{{
    admin off
    auto_https off
    persist_config off
}}
http://:8080 {{
    route {{
        @wrongHost not host localhost
        respond @wrongHost 421
        @wrongOrigin {{
            header Origin *
            not header Origin {PREVIEW_URL}
        }}
        respond @wrongOrigin 403
        @crossSite {{
            header_regexp Sec-Fetch-Site ^(cross-site|same-site)$
            not {{
                method GET
                path /
                header Sec-Fetch-Mode navigate
                header Sec-Fetch-Dest document
                header Sec-Fetch-User ?1
            }}
        }}
        respond @crossSite 403
        header {{
            Referrer-Policy no-referrer
            X-Frame-Options DENY
            Cross-Origin-Resource-Policy same-origin
        }}
        basic_auth {{
            {PREVIEW_USER} {hashed_password}
        }}
        reverse_proxy {candidate}:8501 {{
            header_up -Authorization
            header_up -Proxy-Authorization
            header_down -Access-Control-Allow-*
            header_down Cache-Control no-store
        }}
    }}
}}
"""


def _container_args(name: str, network: str, memory: str, cpus: str, pids: str) -> list[str]:
    return [
        "container", "create", "--name", name, "--label", _LABEL,
        "--pull", "never", "--restart", "no", "--network", network, "--read-only",
        "--tmpfs", _SCRATCH, "--ipc", "none", "--user", "65532:65532",
        "--cap-drop", "ALL", "--security-opt", "no-new-privileges=true",
        "--cpus", cpus, "--memory", memory, "--memory-swap", memory, "--pids-limit", pids,
        "--ulimit", "core=0:0", "--log-driver", "none",
    ]


def _remove(docker: _Docker, kind: str, name: str) -> None:
    flags = ("--force", "--volumes") if kind == "container" else ()
    try:
        docker.call(kind, "rm", *flags, name)
    except RunnerError as error:
        detail = str(error).lower()
        if f"no such {kind}" not in detail and f"{kind} {name} not found" not in detail:
            raise PreviewError(f"Could not remove preview {kind} {name}: {error}") from None


def _check_port_available() -> None:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.bind(("127.0.0.1", PREVIEW_PORT))
    except OSError as error:
        if error.errno == EADDRINUSE or getattr(error, "winerror", None) in {10013, 10048}:
            raise PreviewError(f"Preview port {PREVIEW_PORT} is already in use or reserved.") from None
        raise PreviewError(f"Could not check the preview port {PREVIEW_PORT}.") from None


def _health_status(authorization: str | None = None) -> tuple[int, bytes]:
    headers = {"Host": f"localhost:{PREVIEW_PORT}"}
    if authorization is not None:
        headers["Authorization"] = authorization
    connection = HTTPConnection("127.0.0.1", PREVIEW_PORT, timeout=1)
    try:
        connection.request("GET", "/_stcore/health", headers=headers)
        response = connection.getresponse()
        return response.status, response.read(32)
    finally:
        connection.close()


def _authorization(password: str) -> str:
    return "Basic " + b64encode(f"{PREVIEW_USER}:{password}".encode("ascii")).decode("ascii")


def _authenticated_health(authorization: str) -> bool:
    try:
        return _health_status(authorization) == (200, b"ok")
    except (OSError, HTTPException):
        return False


def _wait_until_healthy(password: str, *, checkpoint: Callable[[], None] | None = None) -> None:
    authorization = _authorization(password)
    deadline = monotonic() + 20
    while monotonic() < deadline:
        if checkpoint is not None:
            checkpoint()
        try:
            if _health_status()[0] != 401:
                raise PreviewError("The preview gateway did not require authentication.")
            if _authenticated_health(authorization):
                return
        except (OSError, HTTPException):
            pass
        sleep(0.25)
    raise PreviewError("The authenticated preview did not become healthy.")


@contextmanager
def open_candidate_preview(
    run_id: str, *, local_root: Path = DEFAULT_LOCAL_ROOT, gateway_image: str | None = None,
    session_id: str | None = None, expected_digest: str | None = None, expires_at: float | None = None,
    checkpoint: Callable[[], None] | None = None,
) -> Iterator[PreviewSession]:
    """Open one validated preview until the foreground caller exits."""
    check = checkpoint or (lambda: None)
    check()
    artifact = load_validated_artifact(run_id, local_root=local_root, checkpoint=checkpoint)
    if expected_digest is not None and artifact.digest != expected_digest:
        raise PreviewError("The saved candidate does not match the report's validated digest.")
    if (session_id is None) != (expires_at is None):
        raise ValueError("A managed preview needs a session ID and expiry.")
    gateway_image = os.environ.get("GGI_PREVIEW_PROXY_IMAGE_ID", "").strip() if gateway_image is None else gateway_image
    if _IMAGE_ID.fullmatch(gateway_image) is None:
        raise PreviewError("Set GGI_PREVIEW_PROXY_IMAGE_ID to the full local Caddy image ID.")
    try:
        with ExitStack() as resources:
            directory = None if session_id is None else _session_directory(session_id)
            if directory is not None:
                directory.mkdir(mode=0o700)
                resources.callback(_remove_session_directory, directory)
            workspace = resources.enter_context(open_candidate_workspace(
                artifact.files, revision=artifact.revision, temp_parent=directory,
                profile=artifact.profile, checkpoint=checkpoint,
            ))
            if workspace_digest(workspace.path) != artifact.digest:
                raise PreviewError("The rebuilt candidate no longer matches the validated digest.")
            check()
            _check_port_available()
            config = resources.enter_context(TemporaryDirectory(prefix="ggi-preview-", dir=directory))
            client_config = Path(config) / "docker"
            client_config.mkdir()
            docker = _Docker(str(client_config))
            _check_engine(docker, artifact.image_id, gateway_image)
            check()
            prefix = _managed_prefix(session_id) if session_id is not None else "ggi-preview-" + uuid4().hex
            candidate, proxy = f"{prefix}-game", f"{prefix}-gateway"
            back, front = f"{prefix}-back", f"{prefix}-front"
            helper = f"{prefix}-hash"
            password = token_urlsafe(32)
            with ExitStack() as hashing:
                hashing.callback(_remove, docker, "container", helper)
                hashed = docker.call(
                    "run", "--rm", "--interactive", "--name", helper, "--label", _LABEL,
                    "--pull", "never", "--network", "none", "--log-driver", "none",
                    "--entrypoint", "caddy", gateway_image, "hash-password", "--bcrypt-cost", "10",
                    input_data=password.encode("ascii") + b"\n",
                ).strip()
            if _BCRYPT.fullmatch(hashed) is None:
                raise PreviewError("Caddy did not return a bcrypt password hash.")
            caddyfile = Path(config) / "Caddyfile"
            caddyfile.write_text(_gateway_config(candidate, hashed.decode("ascii")), encoding="utf-8")

            check()
            resources.callback(_remove, docker, "network", back)
            docker.call(
                "network", "create", "--label", _LABEL, "--driver", "bridge", "--ipv6=false", "--internal",
                "--opt", "com.docker.network.bridge.gateway_mode_ipv4=isolated", back,
            )
            check()
            resources.callback(_remove, docker, "network", front)
            docker.call("network", "create", "--label", _LABEL, "--driver", "bridge", "--ipv6=false", front)
            check()
            resources.callback(_remove, docker, "container", candidate)
            docker.call(
                *_container_args(candidate, back, "768m", "1", "64"),
                "--dns", "127.0.0.1", "--mount", _readonly_bind(workspace.path, "/candidate"),
                "--workdir", "/candidate", "--env", "HOME=/tmp", "--env", "TMPDIR=/tmp",
                "--env", "STREAMLIT_BROWSER_GATHER_USAGE_STATS=false",
                "--entrypoint", "/usr/local/bin/python", artifact.image_id,
                "-B", "-m", "streamlit", "run", "/candidate/app.py", "--server.address", "0.0.0.0",
                "--server.port", "8501", "--server.headless", "true", "--server.fileWatcherType", "none",
            )
            check()
            docker.call("container", "start", candidate)
            check()
            resources.callback(_remove, docker, "container", proxy)
            entrypoint = ("--entrypoint", "caddy", gateway_image)
            if expires_at is not None:
                remaining = int(expires_at - time())
                if remaining <= 0:
                    raise PreviewError("The preview expired during startup.")
                entrypoint = ("--init", "--entrypoint", "/bin/busybox", gateway_image,
                              "timeout", "-s", "KILL", str(remaining), "caddy")
            docker.call(
                *_container_args(proxy, front, "128m", "0.5", "32"),
                "--publish", f"127.0.0.1:{PREVIEW_PORT}:8080", "--sysctl", "net.ipv4.ip_forward=0",
                "--mount", _readonly_bind(caddyfile, "/etc/caddy/Caddyfile"),
                "--tmpfs", "/data:rw,nosuid,nodev,noexec,size=1m,mode=1777",
                "--tmpfs", "/config:rw,nosuid,nodev,noexec,size=1m,mode=1777",
                *entrypoint, "run", "--config", "/etc/caddy/Caddyfile",
            )
            check()
            docker.call("network", "connect", back, proxy)
            check()
            docker.call("container", "start", proxy)
            _wait_until_healthy(password, checkpoint=checkpoint)
            check()
            yield PreviewSession(PREVIEW_URL, PREVIEW_USER, password)
    except (OSError, RunnerError, WorkspaceError, ValidationError) as error:
        raise PreviewError(str(error)) from None


def _managed_prefix(session_id: str) -> str:
    if _RUN_ID.fullmatch(session_id) is None:
        raise PreviewError("Invalid managed preview session ID.")
    return f"ggi-worker-preview-{session_id}"


def _session_directory(session_id: str) -> Path:
    return Path(gettempdir()).resolve() / _managed_prefix(session_id)


def _remove_session_directory(path: Path) -> None:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return
    if (not stat.S_ISDIR(info.st_mode) or path.resolve(strict=True) != path
            or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise PreviewError("Managed preview directory is not a regular directory.")
    rmtree(path)


def cleanup_managed_preview(session_id: str) -> None:
    """Remove only the names reserved for a recorded worker-owned session."""
    prefix = _managed_prefix(session_id)
    errors = []
    with TemporaryDirectory(prefix="ggi-docker-config-") as config:
        docker = _Docker(config)
        for kind, suffix in (("container", "gateway"), ("container", "game"), ("container", "hash"),
                             ("network", "front"), ("network", "back")):
            try:
                _remove(docker, kind, f"{prefix}-{suffix}")
            except PreviewError as error:
                errors.append(str(error))
    if errors:
        raise PreviewError(" ".join(errors))
    _remove_session_directory(_session_directory(session_id))
