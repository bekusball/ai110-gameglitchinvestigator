from pathlib import Path
import subprocess
import sys

import pytest

from repair.workspaces import BASELINE_REVISION, WorkspaceError, open_candidate_workspace


REGRESSION = "candidate_tests/test_regression.py"
ROOT = Path(__file__).resolve().parents[1]


def git(repo, *args, input=None):
    return subprocess.run(
        ["git", "-C", str(repo), *args], input=input, capture_output=True,
        check=True, timeout=10,
    ).stdout


@pytest.fixture
def baseline(tmp_path):
    repo = tmp_path / "game"
    repo.mkdir()
    git(repo, "init", "-q", "--object-format=sha1")
    git(repo, "config", "user.name", "Workspace test")
    git(repo, "config", "user.email", "workspace@example.invalid")
    git(repo, "config", "core.autocrlf", "false")
    files = {
        "app.py": b"from game_state import guess\n",
        "game_state.py": b"from logic_utils import guess\n",
        "logic_utils.py": b"guess = 'pinned'\n",
        "repair/__init__.py": b"",
        "repair/diagnostics.py": b"# trusted diagnostics\n",
        "repair/report_ui.py": b"# trusted UI\n",
        "scripts/worker.py": b"# trusted script\n",
        "tests/test_game.py": b"# trusted test\n",
        "verification/test_known_bug.py": b"# trusted reproduction\n",
        "pytest.ini": b"[pytest]\n",
        "requirements.txt": b"streamlit\n",
        "requirements-dev.txt": b"pytest\n",
        ".env": b"credential=fixture\n",
        ".local/reports.sqlite3": b"fixture database\n",
        "README.md": b"# not an exported source file\n",
        "scripts/credentials.txt": b"fixture credential\n",
    }
    for name, contents in files.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(contents)
    git(repo, "add", "--all")
    git(repo, "commit", "-qm", "Fixture game")
    revision = git(repo, "rev-parse", "HEAD").decode().strip()
    return repo, revision, tmp_path


def test_export_reads_only_pinned_objects_and_leaves_checkout_intact(baseline):
    repo, revision, parent = baseline
    game_file = repo / "logic_utils.py"
    game_file.write_bytes(b"guess = 'new commit'\n")
    git(repo, "commit", "-qam", "Change active revision")
    head = git(repo, "rev-parse", "HEAD")
    game_file.write_bytes(b"guess = 'staged'\n")
    git(repo, "add", "logic_utils.py")
    index_before = git(repo, "ls-files", "--stage")
    game_file.write_bytes(b"guess = 'dirty'\n")
    (repo / "tests" / "local_only.py").write_bytes(b"# untracked\n")
    status = git(repo, "status", "--porcelain")

    with open_candidate_workspace(repository=repo, revision=revision, temp_parent=parent) as workspace:
        path = workspace.path
        assert path != repo
        assert workspace.revision == revision
        assert workspace.diff == ""
        assert (path / "logic_utils.py").read_bytes() == b"guess = 'pinned'\n"
        assert (path / "tests/test_game.py").read_bytes() == b"# trusted test\n"
        assert (path / "verification/test_known_bug.py").is_file()
        for excluded in (".git", ".local", ".env", "README.md", "tests/local_only.py", "scripts/credentials.txt"):
            assert not (path / excluded).exists()
    assert not path.exists()
    assert game_file.read_bytes() == b"guess = 'dirty'\n"
    assert git(repo, "rev-parse", "HEAD") == head
    assert git(repo, "ls-files", "--stage") == index_before
    assert git(repo, "status", "--porcelain") == status


def test_independent_attempts_with_deterministic_diff_and_cleanup(baseline):
    repo, revision, parent = baseline
    options = dict(repository=repo, revision=revision, temp_parent=parent)
    replacements = {"logic_utils.py": "guess = 'candidate'\n", REGRESSION: "def test_regression():\n    assert True\n"}
    with open_candidate_workspace(replacements, **options) as candidate:
        assert (candidate.path / "logic_utils.py").read_bytes() == b"guess = 'candidate'\n"
        assert (candidate.path / REGRESSION).read_bytes() == replacements[REGRESSION].encode()
        assert "--- a/logic_utils.py\n+++ b/logic_utils.py\n" in candidate.diff
        assert f"--- /dev/null\n+++ b/{REGRESSION}\n" in candidate.diff
        assert "guess = 'pinned'" in candidate.diff
        assert str(candidate.path) not in candidate.diff
        with open_candidate_workspace(dict(reversed(list(replacements.items()))), **options) as second:
            assert candidate.path != second.path
            assert second.diff == candidate.diff
        assert not second.path.exists()
        assert candidate.path.is_dir()
        with open_candidate_workspace(**options) as clean:
            assert (clean.path / "logic_utils.py").read_bytes() == b"guess = 'pinned'\n"
            assert not (clean.path / REGRESSION).exists()
    assert not candidate.path.exists()
    assert (repo / "logic_utils.py").read_bytes() == b"guess = 'pinned'\n"


def test_cleanup_when_caller_raises(baseline):
    repo, revision, parent = baseline
    with pytest.raises(RuntimeError, match="caller failure"):
        with open_candidate_workspace(repository=repo, revision=revision, temp_parent=parent) as workspace:
            path = workspace.path
            assert path.is_dir()
            raise RuntimeError("caller failure")
    assert not path.exists()


def test_interrupted_workspace_stops_an_active_git_read_and_removes_the_copy(baseline, monkeypatch):
    repo, revision, parent = baseline
    popen = subprocess.Popen
    started = []

    class SelectionChanged(Exception):
        pass

    def slow_blob_read(command, *args, **kwargs):
        if command[-3:-1] != ["cat-file", "blob"]:
            return popen(command, *args, **kwargs)
        process = popen([sys.executable, "-c", "from time import sleep; sleep(30)"], *args, **kwargs)
        started.append(process)
        return process

    def checkpoint():
        if started:
            assert started[0].poll() is None
            raise SelectionChanged

    monkeypatch.setattr(subprocess, "Popen", slow_blob_read)
    with pytest.raises(SelectionChanged):
        with open_candidate_workspace(repository=repo, revision=revision, temp_parent=parent, checkpoint=checkpoint):
            pytest.fail("An interrupted read must not yield a workspace")
    assert len(started) == 1 and started[0].poll() is not None
    assert list(parent.iterdir()) == [repo]


def test_failed_write_removes_partial_copy(baseline, monkeypatch):
    repo, revision, parent = baseline
    write_bytes = Path.write_bytes

    def fail_during_export(path, data):
        if path.name == "logic_utils.py":
            raise OSError("fixture write failure")
        return write_bytes(path, data)

    monkeypatch.setattr(Path, "write_bytes", fail_during_export)
    with pytest.raises(WorkspaceError, match="Could not write"):
        with open_candidate_workspace(repository=repo, revision=revision, temp_parent=parent):
            pytest.fail("A partial export must not yield a workspace")
    assert list(parent.iterdir()) == [repo]


@pytest.mark.parametrize("name", [
    "../logic_utils.py", "./logic_utils.py", "/logic_utils.py", "C:/logic_utils.py",
    "C:logic_utils.py", "LOGIC_UTILS.PY", "logic_utils.py:stream", "logic_utils.py.",
    "candidate_tests\\test_regression.py", "candidate_tests/other.py",
    "tests/test_game.py", "verification/test_known_bug.py", "repair/storage.py",
    "requirements.txt", ".env",
])
def test_rejects_any_edit_outside_the_exact_allowlist(tmp_path, name):
    with pytest.raises(WorkspaceError, match="not editable"):
        with open_candidate_workspace(
            {"logic_utils.py": "valid\n", name: "outside\n"},
            repository=tmp_path, temp_parent=tmp_path,
        ):
            pytest.fail("Rejected changes must not yield a workspace")
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("contents", ["\x00", "\ud800", b"bytes"])
def test_rejects_non_utf8_text_replacements(tmp_path, contents):
    with pytest.raises(WorkspaceError, match="UTF-8 text"):
        with open_candidate_workspace({"app.py": contents}, temp_parent=tmp_path):
            pytest.fail("Invalid contents must not yield a workspace")
    assert list(tmp_path.iterdir()) == []


def test_missing_pinned_object_reports_error_without_a_workspace(baseline):
    repo, _, parent = baseline
    with pytest.raises(WorkspaceError, match="Pinned commit"):
        with open_candidate_workspace(repository=repo, revision="a" * 40, temp_parent=parent):
            pytest.fail("Missing objects must not yield a workspace")
    assert list(parent.iterdir()) == [repo]


@pytest.mark.parametrize("entry", ["symlink", "symlink-directory", "gitlink", "case-collision", "device-name", "missing-required"])
def test_rejects_unsafe_or_incomplete_pinned_tree(baseline, entry):
    repo, revision, parent = baseline
    blob = git(repo, "hash-object", "-w", "--stdin", input=b"../outside").decode().strip()
    if entry == "symlink":
        git(repo, "update-index", "--add", "--cacheinfo", f"120000,{blob},repair/link.py")
    elif entry == "symlink-directory":
        git(repo, "update-index", "--add", "--cacheinfo", f"120000,{blob},repair/link")
    elif entry == "gitlink":
        git(repo, "update-index", "--add", "--cacheinfo", f"160000,{revision},scripts/nested")
    elif entry == "case-collision":
        git(repo, "update-index", "--add", "--cacheinfo", f"100644,{blob},tests/TEST_GAME.py")
    elif entry == "device-name":
        git(repo, "-c", "core.protectNTFS=false", "update-index", "--add", "--cacheinfo",
            f"100644,{blob},repair/COM1.py")
    else:
        git(repo, "update-index", "--force-remove", "app.py")
    git(repo, "commit", "-qm", "Unsafe fixture tree")
    pin = git(repo, "rev-parse", "HEAD").decode().strip()
    with pytest.raises(WorkspaceError):
        with open_candidate_workspace(repository=repo, revision=pin, temp_parent=parent):
            pytest.fail("Unsafe trees must not yield a workspace")
    assert list(parent.iterdir()) == [repo]


def test_demo_prints_only_expected_changes_and_cleans_up():
    result = subprocess.run(
        [sys.executable, "-m", "scripts.demo_candidate_workspace"],
        cwd=ROOT, capture_output=True, encoding="utf-8", timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert BASELINE_REVISION in result.stdout
    assert [line for line in result.stdout.splitlines() if line.startswith("+++ ")] == [
        f"+++ b/{REGRESSION}", "+++ b/logic_utils.py",
    ]
    assert "Workspace removed." in result.stdout


def test_demo_can_keep_copy_in_a_new_subfolder(tmp_path):
    marker = tmp_path / "leave-alone.txt"
    marker.write_text("existing file", encoding="utf-8")
    result = subprocess.run(
        [sys.executable, "-m", "scripts.demo_candidate_workspace", "--keep-in", str(tmp_path)],
        cwd=ROOT, capture_output=True, encoding="utf-8", timeout=30,
    )
    assert result.returncode == 0, result.stderr
    [kept] = list(tmp_path.glob("ggi-candidate-*"))
    assert f"Candidate workspace {kept}" in result.stdout
    assert "Workspace kept for inspection." in result.stdout
    assert '"Too High": "📉 Go LOWER!"' in (kept / "logic_utils.py").read_text(encoding="utf-8")
    assert (kept / REGRESSION).is_file()
    assert marker.read_text(encoding="utf-8") == "existing file"
