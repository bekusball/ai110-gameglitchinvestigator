# Candidate Source Workspaces

Each repair attempt can start from its own temporary copy of the game and its
trusted tests. Step 10 updates that pin to the fixture commit
`2f9ce884b6a3dad5c4a83cab3345118fae31022d`. Local edits, a newer checkout, and
the revision from a player report do not change the pin. When a developer
chooses a new baseline, future copies will use that commit's files.

The exporter reads the pinned Git objects without checking them out over the
live files. The copy contains the three game files, Python source from
`repair/`, `scripts/`, `tests/`, and `verification/`, plus the pinned pytest
and dependency files. The exporter excludes Git metadata and local data and
rejects linked or unsafe entries in the selected tree.

The workspace API takes full UTF-8 contents keyed by exact relative file
paths. Candidates can replace `app.py`, `game_state.py`, and `logic_utils.py`,
and can add `candidate_tests/test_regression.py`. The tests and supporting
files copied from Git stay outside the edit policy. Each context yields the
temporary path, commit ID, and review diff, then removes the copy on exit.

## Manual checkpoint

Run this from the repository root in PowerShell.

```powershell
.\.venv\Scripts\python.exe -m scripts.demo_candidate_workspace
```

1. Check that the output names the pinned commit and a temporary workspace.
2. Read the diff. It should show the corrected hints in `logic_utils.py` and
   one new regression test covering both directions.
3. Check that the command ends with **Workspace removed.** You can paste the
   printed path into `Test-Path -LiteralPath 'PASTE_PATH_HERE'` to confirm the
   folder is gone. The game files in your checkout should have the same changes
   as before the demo.

This demo prepares and displays files. Use the [restricted runner demo](candidate-runner.md)
to execute the hint checks.

To inspect the files afterward, give the demo an existing parent folder.

```powershell
.\.venv\Scripts\python.exe -m scripts.demo_candidate_workspace --keep-in "C:\path\to\folder"
```

The demo prints the path of a new `ggi-candidate-*` subfolder. That copy stays
until you remove it. Each run creates a separate subfolder.
