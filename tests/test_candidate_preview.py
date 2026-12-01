from base64 import b64encode
import csv
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import re
import socket
from tempfile import TemporaryDirectory

import pytest

from repair import previews
from repair.runner import RunnerError
from repair.validation import workspace_digest
from repair.workspaces import BASELINE_REVISION, REGRESSION_PATH, open_candidate_workspace
from scripts.demo_candidate_workspace import hint_demo_replacements


RUN_ID = "1" * 32
VALIDATION_ID = "2" * 32
IMAGE_ID = "sha256:" + "a" * 64


@pytest.fixture
def records(tmp_path):
    investigations, validations = (tmp_path / "ai-investigations", tmp_path / "validation")
    investigations.mkdir()
    validations.mkdir()
    evidence = validations / f"{VALIDATION_ID}.json"
    evidence.write_text(json.dumps({
        "schema_version": 1, "run_id": VALIDATION_ID, "verdict": "validated",
        "revision": BASELINE_REVISION, "image_id": IMAGE_ID, "candidate_digest": "a" * 64,
        "checks": {
            f"{side}.{check}": {
                "status": "exited", "image_id": IMAGE_ID,
                "exit_code": int(side == "baseline" and check != "ordinary"),
            }
            for side in ("baseline", "candidate") for check in ("ordinary", "trusted_hint", "regression")
        },
    }), encoding="utf-8")
    (investigations / f"{RUN_ID}.json").write_text(json.dumps({
        "schema_version": 1, "run_id": RUN_ID, "status": "validated", "revision": BASELINE_REVISION,
        "image_id": IMAGE_ID, "validation_evidence": str(evidence),
        "proposal": {"finding": "Reversed hints.", "files": {
            "logic_utils.py": "# fixed\n", REGRESSION_PATH: "def test_hint(): assert True\n",
        }},
    }), encoding="utf-8")
    return tmp_path


def test_loads_the_recorded_candidate_and_validation_identity(records):
    artifact = previews.load_validated_artifact(RUN_ID, local_root=records)
    assert artifact.image_id == IMAGE_ID
    assert artifact.digest == "a" * 64
    assert set(artifact.files) == {"logic_utils.py", REGRESSION_PATH}


def test_unvalidated_evidence_cannot_launch(records):
    path = records / "validation" / f"{VALIDATION_ID}.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["verdict"] = "rejected"
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(previews.PreviewError, match="successful validation"):
        previews.load_validated_artifact(RUN_ID, local_root=records)


def test_must_select_a_local_investigation_id(records):
    with pytest.raises(previews.PreviewError, match="investigation ID"):
        previews.load_validated_artifact("../outside", local_root=records)


def _update_record(records, directory, run_id, **changes):
    path = records / directory / f"{run_id}.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data.update(changes)
    path.write_text(json.dumps(data), encoding="utf-8")


@pytest.mark.parametrize("changes, warning", [
    ({"validation_evidence": "outside/22222222222222222222222222222222.json"}, "local validation"),
    ({"status": "unsupported"}, "validated result"),
    ({"revision": "b" * 40}, "pinned game revision"),
    ({"image_id": "sha256:" + "b" * 64}, "matching successful validation"),
    ({"proposal": {"finding": "Hint fix", "files": {"app.py": "forged"}}}, "proposal contract"),
])
def test_rejects_ineligible_investigation_records(records, changes, warning):
    _update_record(records, "ai-investigations", RUN_ID, **changes)
    with pytest.raises(previews.PreviewError, match=warning):
        previews.load_validated_artifact(RUN_ID, local_root=records)


def test_rejects_missing_test_evidence(records):
    _update_record(records, "validation", VALIDATION_ID, checks={})
    with pytest.raises(previews.PreviewError, match="required test results"):
        previews.load_validated_artifact(RUN_ID, local_root=records)


def test_modified_proposal_is_rejected_before_docker(verified_records, monkeypatch):
    def unexpected_docker(config):
        pytest.fail("The launcher must verify the candidate digest before Docker access.")

    path = verified_records / "ai-investigations" / f"{RUN_ID}.json"
    proposal = json.loads(path.read_text(encoding="utf-8"))["proposal"]
    proposal["files"]["logic_utils.py"] += "\n# Edited after validation."
    _update_record(verified_records, "ai-investigations", RUN_ID, proposal=proposal)
    monkeypatch.setattr(previews, "_Docker", unexpected_docker)
    with pytest.raises(previews.PreviewError, match="validated digest"):
        with previews.open_candidate_preview(RUN_ID, local_root=verified_records, gateway_image=IMAGE_ID):
            pytest.fail("A modified artifact must never open a session.")


@pytest.fixture
def verified_records(records):
    with open_candidate_workspace() as baseline:
        files = hint_demo_replacements(baseline.path)
    with open_candidate_workspace(files) as candidate:
        digest = workspace_digest(candidate.path)
    _update_record(records, "ai-investigations", RUN_ID, proposal={"finding": "Hint fix", "files": files})
    _update_record(records, "validation", VALIDATION_ID, candidate_digest=digest)
    return records


class RecordingDocker:
    def __init__(self, *, fail_start=False):
        self.calls = []
        self.fail_start = fail_start

    def call(self, *args, input_data=None):
        self.calls.append(args)
        if args[0] == "info":
            return b"linux true true true true"
        if args[0] == "version":
            return b"28.0.4"
        if args[:2] == ("image", "inspect"):
            return args[-1].encode("ascii") + b" linux"
        if args[0] == "run":
            assert input_data and input_data.endswith(b"\n")
            assert input_data.strip().decode("ascii") not in args
            return b"$2a$10$" + b"a" * 53
        if args[:2] == ("container", "start") and args[-1].endswith("-gateway") and self.fail_start:
            raise RunnerError("port is already allocated")
        return b""


@pytest.mark.parametrize("condition", ["cancellation", "startup", "stopped_game"])
def test_removes_only_its_resources_on_failure_or_cancellation(verified_records, monkeypatch, condition):
    docker = RecordingDocker(fail_start=condition == "startup")
    monkeypatch.setattr(previews, "_Docker", lambda _: docker)
    monkeypatch.setattr(previews, "_check_port_available", lambda: None)
    monkeypatch.setattr(previews, "_wait_until_healthy", lambda _: None)
    monkeypatch.setattr(previews, "sleep", lambda _: None)
    monkeypatch.setattr(previews, "_authenticated_health", lambda _: False)
    expected = {
        "cancellation": pytest.raises(KeyboardInterrupt),
        "startup": pytest.raises(previews.PreviewError, match="port is already allocated"),
        "stopped_game": pytest.raises(previews.PreviewError, match="game stopped responding"),
    }
    with expected[condition]:
        with previews.open_candidate_preview(RUN_ID, local_root=verified_records, gateway_image=IMAGE_ID) as session:
            assert session.password and session.password not in repr(session)
            if condition == "stopped_game":
                session.wait()
            raise KeyboardInterrupt

    created_networks = [call[-1] for call in docker.calls if call[:2] == ("network", "create")]
    created_containers = [call[call.index("--name") + 1] for call in docker.calls
                          if call[:2] == ("container", "create")]
    assert len(created_networks) == len(created_containers) == 2
    candidate_create = next(call for call in docker.calls if created_containers[0] in call and "--mount" in call)
    _, source, *_ = next(csv.reader([candidate_create[candidate_create.index("--mount") + 1]]))
    assert not Path(source.removeprefix("src=")).exists()
    assert docker.calls[-4:] == [
        ("container", "rm", "--force", "--volumes", created_containers[1]),
        ("container", "rm", "--force", "--volumes", created_containers[0]),
        ("network", "rm", created_networks[1]),
        ("network", "rm", created_networks[0]),
    ]


def _request(path, *, auth=None, host=None, origin=None, fetch_site=None, user_navigation=False):
    headers = {"Host": host or f"localhost:{previews.PREVIEW_PORT}"}
    if auth:
        headers["Authorization"] = auth
    if origin:
        headers["Origin"] = origin
    if fetch_site:
        headers["Sec-Fetch-Site"] = fetch_site
    if user_navigation:
        headers.update({"Sec-Fetch-Mode": "navigate", "Sec-Fetch-Dest": "document", "Sec-Fetch-User": "?1"})
    connection = HTTPConnection("127.0.0.1", previews.PREVIEW_PORT, timeout=3)
    try:
        connection.request("GET", path, headers=headers)
        response = connection.getresponse()
        return response.status, response.read()
    finally:
        connection.close()


def test_docker_preview_auth_isolation_and_cleanup(verified_records, monkeypatch):
    if os.environ.get("GGI_RUN_DOCKER_TESTS") != "1":
        pytest.skip("Set GGI_RUN_DOCKER_TESTS=1 to exercise the real preview.")
    from websockets.exceptions import InvalidStatus
    from websockets.sync.client import connect

    image = os.environ["GGI_RUNNER_IMAGE_ID"]
    _update_record(verified_records, "ai-investigations", RUN_ID, image_id=image)
    checks = {
        name: {"status": "exited", "image_id": image, "exit_code": code}
        for name, code in previews._EXPECTED_EXITS.items()
    }
    _update_record(verified_records, "validation", VALIDATION_ID, image_id=image, checks=checks)
    monkeypatch.setenv("GGI_TEST_SECRET_MARKER", "synthetic env marker")
    with TemporaryDirectory() as config:
        docker = previews._Docker(config)

        def resources():
            label = f"label={previews._LABEL}"
            containers = docker.call("container", "ls", "-a", "--filter", label, "--format", "{{.Names}}")
            networks = docker.call("network", "ls", "--filter", label, "--format", "{{.Name}}")
            return set(containers.decode("ascii").splitlines()), set(networks.decode("ascii").splitlines())

        before = resources()
        with previews.open_candidate_preview(RUN_ID, local_root=verified_records) as session:
            active = resources()
            candidate, = [name for name in active[0] - before[0] if name.endswith("-game")]
            auth = "Basic " + b64encode(f"{session.username}:{session.password}".encode()).decode()
            assert _request("/")[0] == 401
            assert _request("/", auth="Basic d3Jvbmc6d3Jvbmc=")[0] == 401
            status, html = _request("/", auth=auth)
            assert status == 200
            asset = re.search(rb'src="(\./[^"]+\.js)"', html)
            assert asset
            path = asset[1][1:].decode()
            assert _request(path)[0] == 401
            assert _request(path, auth=auth)[0] == 200
            assert _request("/", auth=auth, host="unexpected.example")[0] == 421
            assert _request("/", auth=auth, origin="http://unexpected.example")[0] == 403
            assert _request("/", auth=auth, fetch_site="same-site")[0] == 403
            assert _request("/", fetch_site="cross-site", user_navigation=True)[0] == 401
            assert _request("/", auth=auth, fetch_site="cross-site", user_navigation=True)[0] == 200
            assert _request(path, auth=auth, fetch_site="cross-site", user_navigation=True)[0] == 403
            stream = f"ws://localhost:{previews.PREVIEW_PORT}/_stcore/stream"
            for headers, origin, rejected_status in (
                ({}, session.url, 401),
                ({"Authorization": auth}, "http://unexpected.example", 403),
            ):
                with pytest.raises(InvalidStatus) as error:
                    connect(stream, additional_headers=headers, origin=origin, proxy=None, open_timeout=3)
                assert error.value.response.status_code == rejected_status
            with connect(stream, additional_headers={"Authorization": auth},
                         origin=session.url, proxy=None, open_timeout=3):
                pass

            with pytest.raises(previews.PreviewError, match="already in use"):
                with previews.open_candidate_preview(RUN_ID, local_root=verified_records):
                    pytest.fail("A second preview must not take over the first session.")
            assert resources() == active
            assert _request("/_stcore/health", auth=auth) == (200, b"ok")

            metadata = json.loads(docker.call("container", "inspect", candidate))[0]
            assert set(metadata["NetworkSettings"]["Networks"]) == {
                name for name in active[1] - before[1] if name.endswith("-back")
            }
            assert not metadata["HostConfig"]["PortBindings"]
            assert [(mount["Destination"], mount["RW"]) for mount in metadata["Mounts"]] == [("/candidate", False)]
            probe = """
import os
from pathlib import Path
import socket

assert os.getuid() == 65532
assert "GGI_TEST_SECRET_MARKER" not in os.environ
assert "OPENAI_API_KEY" not in os.environ
assert not Path("/candidate/.local").exists()
assert not Path("/var/run/docker.sock").exists()
assert all(route.split()[1] != "00000000" for route in Path("/proc/net/route").read_text().splitlines()[1:])
for address in ("192.0.2.1", "host.docker.internal"):
    try:
        socket.create_connection((address, 80), timeout=0.5)
    except OSError:
        pass
    else:
        raise AssertionError(f"Unexpected network access to {address}")
"""
            docker.call("container", "exec", candidate, "/usr/local/bin/python", "-B", "-c", probe)
        assert resources() == before
        with pytest.raises(OSError):
            with socket.create_connection(("127.0.0.1", previews.PREVIEW_PORT), timeout=1):
                pytest.fail("The preview still accepts connections after cleanup.")
