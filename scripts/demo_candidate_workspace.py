"""Show a candidate hint fix without running candidate code."""

import argparse
from io import TextIOWrapper
from pathlib import Path
import shutil
import sys
from tempfile import mkdtemp

from repair.workspaces import REGRESSION_PATH, WorkspaceError, open_candidate_workspace


_REVERSED_HINTS = '        "Too High": "📈 Go HIGHER!",\n        "Too Low": "📉 Go LOWER!",'
_CORRECT_HINTS = '        "Too High": "📉 Go LOWER!",\n        "Too Low": "📈 Go HIGHER!",'
_DEMO_BUG_COMMENT = "    # BUG-001: preserve the reversed directions for the repair demo.\n"
_REGRESSION = """from logic_utils import get_hint_message


def test_hints_point_toward_the_secret():
    assert "LOWER" in get_hint_message("Too High")
    assert "HIGHER" in get_hint_message("Too Low")
"""


def _keep_copy(source: Path, parent: Path) -> Path:
    parent = parent.resolve(strict=True)
    destination = Path(mkdtemp(prefix="ggi-candidate-", dir=parent))
    try:
        shutil.copytree(source, destination, dirs_exist_ok=True)
    except BaseException:
        shutil.rmtree(destination)
        raise
    return destination


def hint_demo_replacements(baseline: Path) -> dict[str, str]:
    original = (baseline / "logic_utils.py").read_bytes().decode("utf-8")
    if original.count(_REVERSED_HINTS) != 1:
        raise WorkspaceError("The pinned game does not contain the expected reversed hint mapping.")
    return {
        "logic_utils.py": original.replace(_REVERSED_HINTS, _CORRECT_HINTS).replace(_DEMO_BUG_COMMENT, "", 1),
        REGRESSION_PATH: _REGRESSION,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--keep-in", type=Path, metavar="FOLDER",
                        help="Save a copy in a new subfolder of an existing folder.")
    args = parser.parse_args(argv)
    if isinstance(sys.stdout, TextIOWrapper):
        sys.stdout.reconfigure(encoding="utf-8")
    try:
        with open_candidate_workspace() as baseline:
            replacements = hint_demo_replacements(baseline.path)
        with open_candidate_workspace(replacements) as candidate:
            path = candidate.path
            kept_path = _keep_copy(path, args.keep_in) if args.keep_in is not None else None
            print(f"Pinned baseline {candidate.revision}")
            print(f"Candidate workspace {kept_path or path}")
            print(candidate.diff, end="")
    except (OSError, UnicodeError, WorkspaceError) as error:
        print(f"Candidate demo failed: {error}", file=sys.stderr)
        return 1
    if path.exists():
        print("Candidate demo failed: workspace was not removed.", file=sys.stderr)
        return 1
    print("Workspace kept for inspection." if kept_path is not None else "Workspace removed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
