"""Stage candidate source files without executing them."""

from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from difflib import unified_diff
from io import StringIO
import os
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory, gettempdir
from time import monotonic

from repair.profiles import RepairProfile


BASELINE_REVISION = "2f9ce884b6a3dad5c4a83cab3345118fae31022d"
REGRESSION_PATH = "candidate_tests/test_regression.py"
_REPOSITORY = Path(__file__).resolve().parents[1]
_GAME_FILES = ("app.py", "game_state.py", "logic_utils.py")
_ROOT_FILES = (*_GAME_FILES, "pytest.ini", "requirements.txt", "requirements-dev.txt")
_PYTHON_TREES = ("repair", "scripts", "tests", "verification")
_REQUIRED_FILES = {*_ROOT_FILES, "repair/__init__.py", "repair/diagnostics.py", "repair/report_ui.py"}
_EDITABLE_FILES = {*_GAME_FILES, REGRESSION_PATH}
_COMMIT_ID = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})")
_GIT_TIMEOUT = 10
_PATH_SEGMENT = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*")
_WINDOWS_DEVICES = {"CON", "PRN", "AUX", "NUL", *(f"{p}{n}" for p in ("COM", "LPT") for n in range(10))}
_GIT_LOCATION_OVERRIDES = {
    "GIT_DIR", "GIT_COMMON_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_NAMESPACE", "GIT_QUARANTINE_PATH",
    "GIT_LITERAL_PATHSPECS", "GIT_GLOB_PATHSPECS", "GIT_NOGLOB_PATHSPECS", "GIT_ICASE_PATHSPECS",
}


class WorkspaceError(RuntimeError):
    """The requested workspace could not be prepared."""


@dataclass(frozen=True)
class CandidateWorkspace:
    path: Path
    revision: str
    diff: str


def _interruptible_git(command: list[str], env: dict[str, str], checkpoint: Callable[[], None]) -> bytes:
    checkpoint()
    deadline = monotonic() + _GIT_TIMEOUT
    with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env) as process:
        try:
            while True:
                remaining = deadline - monotonic()
                if remaining <= 0:
                    raise subprocess.TimeoutExpired(command, _GIT_TIMEOUT)
                try:
                    output, diagnostics = process.communicate(timeout=min(0.1, remaining))
                    break
                except subprocess.TimeoutExpired:
                    checkpoint()
        finally:
            if process.poll() is None:
                process.kill()
                process.communicate()
        if process.returncode:
            raise subprocess.CalledProcessError(process.returncode, command, output, diagnostics)
        return output


def _git(repository: Path, *args: str, error: str, checkpoint: Callable[[], None] | None = None) -> bytes:
    # Environment overrides can redirect read-only Git commands to a different
    # object store. Always use the developer-selected checkout explicitly.
    env = {name: value for name, value in os.environ.items()
           if name.upper() not in _GIT_LOCATION_OVERRIDES and name.upper() != "OPENAI_API_KEY"}
    env.update(GIT_NO_LAZY_FETCH="1", GIT_TERMINAL_PROMPT="0")
    command = ["git", "--no-replace-objects", "--no-optional-locks", "-C", str(repository), *args]
    try:
        if checkpoint is not None:
            return _interruptible_git(command, env, checkpoint)
        return subprocess.run(command, capture_output=True, check=True, timeout=_GIT_TIMEOUT, env=env).stdout
    except FileNotFoundError:
        raise WorkspaceError("Git is required to prepare a candidate workspace.") from None
    except subprocess.TimeoutExpired:
        raise WorkspaceError("Reading pinned workspace files from Git timed out.") from None
    except (OSError, subprocess.CalledProcessError):
        raise WorkspaceError(error) from None


def read_pinned_game_sources(
    files: Mapping[str, str], *, checkpoint: Callable[[], None] | None = None,
) -> dict[str, str]:
    """Read the pinned counterpart of each proposed game file without exporting a workspace."""
    return {
        name: _git(_REPOSITORY, "show", f"{BASELINE_REVISION}:{name}",
                   error="Could not read the pinned game source.", checkpoint=checkpoint).decode("utf-8")
        for name in _GAME_FILES if name in files
    }


def _tree_files(repository: Path, revision: str, checkpoint: Callable[[], None] | None) -> dict[str, str]:
    if not isinstance(revision, str) or _COMMIT_ID.fullmatch(revision) is None:
        raise WorkspaceError("Pinned revision must be a full Git commit ID.")

    root = _git(repository, "rev-parse", "--show-toplevel", error="Candidate source must be a local Git checkout.",
                checkpoint=checkpoint)
    if Path(os.fsdecode(root.rstrip(b"\r\n"))).resolve() != repository:
        raise WorkspaceError("Candidate source must be the root of its Git checkout.")
    kind = _git(repository, "cat-file", "-t", revision, error="Pinned commit is unavailable in the local checkout.",
                checkpoint=checkpoint)
    if kind.strip() != b"commit":
        raise WorkspaceError("Pinned revision must identify a Git commit.")

    entries = _git(
        repository, "ls-tree", "-r", "-t", "-z", "--full-tree", revision, "--",
        *_ROOT_FILES, *_PYTHON_TREES, error="Could not read the pinned commit tree.", checkpoint=checkpoint,
    )
    files = {}
    seen = set()
    for entry in entries.split(b"\0"):
        if not entry:
            continue
        metadata, raw_path = entry.split(b"\t", 1)
        mode, kind, object_id = metadata.split()
        name = _safe_path(raw_path)
        folded = name.casefold()
        if folded in seen:
            raise WorkspaceError("Pinned tree contains paths that collide on Windows.")
        seen.add(folded)
        if (mode, kind) == (b"040000", b"tree"):
            continue
        if mode not in (b"100644", b"100755") or kind != b"blob":
            raise WorkspaceError("Pinned tree contains a link or special Git entry.")
        if name in _ROOT_FILES or (name.partition("/")[0] in _PYTHON_TREES and name.endswith(".py")):
            files[name] = object_id.decode("ascii")
    missing = _REQUIRED_FILES - files.keys()
    if missing:
        raise WorkspaceError(f"Pinned commit is missing required files: {', '.join(sorted(missing))}.")
    return files


def _safe_path(raw_path: bytes) -> str:
    try:
        path = raw_path.decode("ascii")
    except UnicodeDecodeError:
        raise WorkspaceError("Pinned tree contains an unsafe export path.") from None
    for part in path.split("/"):
        if (_PATH_SEGMENT.fullmatch(part) is None or part.endswith(".")
                or part.partition(".")[0].upper() in _WINDOWS_DEVICES):
            raise WorkspaceError("Pinned tree contains an unsafe export path.")
    return path


def _replacement_bytes(replacements: Mapping[str, str] | None) -> dict[str, bytes]:
    encoded = {}
    if replacements is None:
        return encoded
    if not isinstance(replacements, Mapping):
        raise WorkspaceError("Candidate replacements must map file paths to UTF-8 text.")
    for name, text in replacements.items():
        if name not in _EDITABLE_FILES:
            raise WorkspaceError(f"Candidate path is not editable: {name!r}.")
        if not isinstance(text, str) or "\0" in text:
            raise WorkspaceError(f"Replacement for {name} must be UTF-8 text without NUL characters.")
        try:
            encoded[name] = text.encode("utf-8")
        except UnicodeEncodeError:
            raise WorkspaceError(f"Replacement for {name} must be UTF-8 text.") from None
    return encoded


def _review_diff(name: str, original: bytes | None, candidate: bytes) -> str:
    if original == candidate:
        return ""
    try:
        before = StringIO((original or b"").decode("utf-8"), newline="\n").readlines()
    except UnicodeDecodeError:
        raise WorkspaceError(f"Pinned file {name} is not UTF-8 text.") from None
    after = StringIO(candidate.decode("utf-8"), newline="\n").readlines()
    source = "/dev/null" if original is None else f"a/{name}"
    target = f"b/{name}"
    if not before and not after:
        # difflib emits nothing for an empty file addition.
        return f"--- {source}\n+++ {target}\n"
    lines = unified_diff(before, after, fromfile=source, tofile=target)
    return "".join(line if line.endswith("\n") else line + "\n\\ No newline at end of file\n" for line in lines)


def _materialize(
    repository: Path, root: Path, files: dict[str, str], edits: dict[str, bytes],
    checkpoint: Callable[[], None] | None,
) -> str:
    changes = {}
    for name, oid in files.items():
        original = _git(repository, "cat-file", "blob", oid, error=f"Could not read pinned file {name}.",
                        checkpoint=checkpoint)
        contents = edits.get(name, original)
        if name in edits:
            changes[name] = _review_diff(name, original, contents)
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(contents)
    if REGRESSION_PATH in edits:
        target = root / REGRESSION_PATH
        target.parent.mkdir()
        target.write_bytes(edits[REGRESSION_PATH])
        changes[REGRESSION_PATH] = _review_diff(REGRESSION_PATH, None, edits[REGRESSION_PATH])
    return "".join(changes[name] for name in sorted(changes))


@contextmanager
def open_candidate_workspace(
    replacements: Mapping[str, str] | None = None,
    *,
    repository: Path = _REPOSITORY,
    revision: str = BASELINE_REVISION,
    temp_parent: Path | None = None,
    profile: RepairProfile = RepairProfile.HINT_DEMO,
    checkpoint: Callable[[], None] | None = None,
) -> Iterator[CandidateWorkspace]:
    """Yield a temporary source copy, allowing a checkpoint to interrupt Git reads."""
    edits = _replacement_bytes(replacements)
    try:
        repository = repository.resolve(strict=True)
        parent = Path(gettempdir() if temp_parent is None else temp_parent).resolve(strict=True)
    except OSError:
        raise WorkspaceError("Candidate repository or temporary directory is unavailable.") from None
    if parent.is_relative_to(repository):
        raise WorkspaceError("Candidate workspaces must be outside the source checkout.")
    files = _tree_files(repository, revision, checkpoint)
    try:
        temporary = TemporaryDirectory(prefix="ggi-candidate-", dir=parent)
    except OSError:
        raise WorkspaceError("Could not create a temporary candidate workspace.") from None
    with temporary as directory:
        path = Path(directory)
        try:
            diff = _materialize(repository, path, files, edits, checkpoint)
            if profile is RepairProfile.PLAYER_REPORT:
                # The pinned reporting suite uses the submit button to drive
                # gameplay. Its label is not part of those reporting checks.
                test = path / "tests" / "test_reporting_app.py"
                source = test.read_text(encoding="utf-8")
                selector = '    click(app, "Submit Guess 🚀")'
                if source.count(selector) != 1:
                    raise WorkspaceError("Could not locate the pinned submit-button test selector.")
                test.write_text(source.replace(selector, "    app.button[0].click().run()\n    assert not app.exception"),
                                encoding="utf-8", newline="\n")
        except OSError:
            raise WorkspaceError("Could not write the candidate workspace.") from None
        yield CandidateWorkspace(path, revision, diff)
