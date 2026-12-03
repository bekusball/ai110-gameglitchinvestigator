import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from uuid import uuid4

import pytest

from repair import runner
from repair.workspaces import BASELINE_REVISION, CandidateWorkspace, REGRESSION_PATH


IMAGE = "sha256:" + "a" * 64


def test_check_set_uses_fixed_command_and_restricted_container(tmp_path):
    args = runner._container_args("ggi-candidate-fixture", tmp_path, runner.CheckSet.TRUSTED_HINT, IMAGE)
    for option, value in {
        "--network": "none",
        "--user": "65532:65532",
        "--cap-drop": "ALL",
        "--security-opt": "no-new-privileges=true",
        "--cpus": "1",
        "--memory": "768m",
        "--memory-swap": "768m",
        "--pids-limit": "64",
        "--pull": "never",
    }.items():
        assert args[args.index(option) + 1] == value
    assert "--read-only" in args
    assert args.count("--mount") == 1
    mount = args[args.index("--mount") + 1]
    assert str(tmp_path) in mount and "dst=/candidate" in mount and "readonly" in mount
    assert "--privileged" not in args
    assert args[args.index(IMAGE) + 1:] == [
        "-B", "-m", "pytest", "-q", "-p", "no:cacheprovider", "--basetemp=/tmp/pytest",
        "verification/known_bugs/test_reported_bugs.py", "-k", "bug_001",
    ]


def test_terminal_control_characters_are_escaped_in_output():
    assert runner._safe_output(b"first\r\nsecond\x1b[31m\x00") == "first\nsecond\\x1b[31m\\x00"


def test_capture_stops_at_the_output_limit():
    result = runner._capture(
        [sys.executable, "-c", "import os; os.write(1, b'x' * 100000)"], dict(os.environ),
    )
    assert result.stopped_for == "output_limit"
    assert len(result.output) == 64 * 1024


def test_capture_stops_waiting_at_deadline(monkeypatch):
    monkeypatch.setattr(runner, "_RUN_SECONDS", 0.2)
    result = runner._capture(
        [sys.executable, "-c", "import time; time.sleep(20)"], dict(os.environ),
    )
    assert result.stopped_for == "timed_out"


def test_missing_docker_fails_closed(monkeypatch, tmp_path):
    def missing(*args, **kwargs):
        raise FileNotFoundError

    monkeypatch.setenv("GGI_RUNNER_IMAGE_ID", IMAGE)
    monkeypatch.setattr(subprocess, "run", missing)
    result = runner.run_candidate(CandidateWorkspace(tmp_path, BASELINE_REVISION, ""), runner.CheckSet.REGRESSION)
    assert result.status == "infrastructure_error"
    assert result.reason and "Docker CLI" in result.reason


def test_missing_image_does_not_start_a_container(monkeypatch, tmp_path):
    def call(self, *args):
        if args[0] == "info":
            return b"linux true true true true"
        assert args[0:2] == ("image", "inspect")
        raise runner.RunnerError("No such image")

    monkeypatch.setenv("GGI_RUNNER_IMAGE_ID", IMAGE)
    monkeypatch.setattr(runner._Docker, "call", call)
    result = runner.run_candidate(CandidateWorkspace(tmp_path, BASELINE_REVISION, ""), runner.CheckSet.REGRESSION)
    assert result.status == "infrastructure_error"
    assert result.reason == "No such image"


class RecordingDocker(runner._Docker):
    def __init__(self, *, cleanup_failure=False):
        self.calls = []
        self.cleanup_failure = cleanup_failure

    def call(self, *args):
        self.calls.append(args)
        if self.cleanup_failure and args[1] == "rm":
            raise runner.RunnerError("Docker stopped responding")
        return b""

    def attach(self, name):
        if self.cleanup_failure:
            return runner._Attached(b"partial output", "timed_out")
        raise KeyboardInterrupt


def test_cancellation_removes_only_current_container(tmp_path):
    docker = RecordingDocker()
    with pytest.raises(KeyboardInterrupt):
        runner._run_container(docker, tmp_path, runner.CheckSet.REGRESSION, IMAGE)
    create, remove = docker.calls
    name = create[create.index("--name") + 1]
    assert remove == ("container", "rm", "--force", "--volumes", name)


def test_cleanup_failure_reports_container_for_recovery(tmp_path):
    docker = RecordingDocker(cleanup_failure=True)
    result = runner._run_container(docker, tmp_path, runner.CheckSet.REGRESSION, IMAGE)
    assert result.status == "infrastructure_error"
    name = result.cleanup_container
    assert name is not None and name == docker.calls[-1][-1]
    assert result.reason and "exceeded" in result.reason and name in result.reason


@pytest.fixture
def docker_probe(tmp_path, monkeypatch):
    if os.environ.get("GGI_RUN_DOCKER_TESTS") != "1":
        pytest.skip("Set GGI_RUN_DOCKER_TESTS=1 to verify the real Docker Desktop engine")
    monkeypatch.setattr(runner, "_LABEL", f"io.ggi.runner-test={uuid4().hex}")
    workspace = tmp_path / "candidate"
    probe = workspace / REGRESSION_PATH
    probe.parent.mkdir(parents=True)

    def execute(source):
        probe.write_text(source, encoding="utf-8")
        with TemporaryDirectory() as config:
            docker = runner._Docker(config)
            before = docker.call("container", "ls", "-aq", "--filter", f"label={runner._LABEL}").split()
            result = runner.run_candidate(
                CandidateWorkspace(workspace, BASELINE_REVISION, ""), runner.CheckSet.REGRESSION,
            )
            after = docker.call("container", "ls", "-aq", "--filter", f"label={runner._LABEL}").split()
        assert set(after) == set(before)
        assert probe.read_text(encoding="utf-8") == source
        assert not (workspace / "unexpected-write").exists()
        return result

    return execute


def test_docker_enforces_filesystem_network_and_resource_settings(docker_probe, tmp_path, monkeypatch):
    sentinel = tmp_path / "outside-candidate.txt"
    sentinel.write_text("synthetic file marker", encoding="utf-8")
    drive = sentinel.drive.rstrip(":").lower()
    tail = "/".join(sentinel.parts[1:])
    host_paths = [f"/run/desktop/mnt/host/{drive}/{tail}", f"/host_mnt/{drive}/{tail}"]
    monkeypatch.setenv("GGI_TEST_SECRET_MARKER", "synthetic env marker")
    result = docker_probe(f"""
import os
from pathlib import Path
import socket
import pytest

def test_boundary():
    assert os.getuid() == 65532
    status = Path("/proc/self/status").read_text()
    assert "CapEff:\\t0000000000000000" in status
    assert "NoNewPrivs:\\t1" in status
    assert "GGI_TEST_SECRET_MARKER" not in os.environ
    for path in {host_paths!r} + ["/var/run/docker.sock", "/candidate/outside-candidate.txt"]:
        assert not Path(path).exists()
    with pytest.raises(OSError):
        Path("/candidate/unexpected-write").write_text("write")
    with pytest.raises(OSError):
        Path("/unexpected-write").write_text("write")
    assert {{name for _, name in socket.if_nameindex()}} == {{"lo"}}
    with pytest.raises(OSError):
        socket.create_connection(("192.0.2.1", 80), timeout=0.2)
    cg = Path("/sys/fs/cgroup")
    assert (cg / "memory.max").read_text().strip() == str(768 * 1024 * 1024)
    assert (cg / "memory.swap.max").read_text().strip() == "0"
    assert (cg / "pids.max").read_text().strip() == "64"
    quota, period = (cg / "cpu.max").read_text().split()
    assert int(quota) == int(period)
    Path("/tmp/candidate-scratch").write_text("scratch")
    stats = os.statvfs("/tmp")
    assert stats.f_blocks * stats.f_frsize == 64 * 1024 * 1024
""")
    assert (result.status, result.exit_code) == ("exited", 0), result.output + str(result.reason)


def test_docker_stops_and_removes_timed_out_container(docker_probe, monkeypatch):
    monkeypatch.setattr(runner, "_RUN_SECONDS", 3)
    result = docker_probe("import time\ndef test_slow():\n    time.sleep(20)\n")
    assert result.status == "timed_out", result.reason


def test_docker_stops_and_removes_output_flood(docker_probe):
    result = docker_probe("""
import os
def test_output(capfd):
    with capfd.disabled():
        os.write(1, b'x' * 100000)
""")
    assert result.status == "output_limit", result.reason
    assert len(result.output.encode("utf-8")) <= 64 * 1024


def test_docker_stops_and_removes_container_at_memory_limit(docker_probe):
    result = docker_probe("def test_memory():\n    assert bytearray(800 * 1024 * 1024)\n")
    assert result.status == "memory_limit", result.output + str(result.reason)
