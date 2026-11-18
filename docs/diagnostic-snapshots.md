# Diagnostic Snapshots — M2, Step 03

This step adds diagnostic capture and in-memory gameplay events. Report forms,
storage, recovery codes, and developer access are not implemented by this step.

## What Is Captured

The allowlist in [repair/diagnostics.py](../repair/diagnostics.py) selects only:

- Game difficulty, numeric secret, attempt counter and limit, score, status,
  and up to 20 recent numeric guesses.
- Up to 20 recent events from the current round: accepted guess and outcome,
  displayed hint (or null when hidden), before/after counters, scores and status,
  plus the attempts-left and score values rendered before submission.
- Rejected-input categories: empty, not an integer, or out of range. Arbitrary
  raw input and error text are never stored in events.
- A schema version and source identity: Git revision when available, plus a
  SHA-256 digest over the names, byte lengths, and contents of `app.py`,
  `game_state.py`, and `logic_utils.py` in that order. The digest also distinguishes
  uncommitted game changes. A missing Git executable or revision produces null;
  an unreadable game source file produces a capture error, not a guessed identity.

Extra keys are excluded at every level. Missing or invalid required fields raise
`ValueError` without echoing their values. Integers exclude booleans and must fit
in signed 64 bits; hints have a 512-character limit. Complete snapshots must fit
within 32 KiB when serialized as compact UTF-8 JSON. Oversized snapshots are
rejected instead of silently dropping evidence to fit.

The game secret is reproducibility data, not an infrastructure credential.
No full session, environment variables, recovery codes, cookies, repository paths,
or remotes are captured. The allowlist is field selection, not a general-purpose
personal-information detector; the later report form still needs text guidance.

`record_guess` returns a new bounded event list. `capture_snapshot` returns a
detached dictionary: subsequent mutations to its input game, events, or source
metadata cannot change it. The later reporting UI will call it when the form
opens and retain that result through submission retries.

The Streamlit app records events only when a guess is submitted. Other reruns,
including ones after game over, retain the last event. Restart and difficulty
changes clear the previous round's events. Events live only in the current
session; capturing a snapshot does not save or transmit anything.

## Manual Check Before Commit

From the repository root in PowerShell:

```powershell
.\.venv\Scripts\python.exe -m scripts.demo_diagnostics
```

The demonstration uses the real game functions with secret 50 and repeated guesses
of 90. Inspect the printed snapshot and confirm:

1. The secret is 50, the history contains seven guesses of 90, and the final status
   is `lost`.
2. The first event records `Too High`, a `Go HIGHER!` hint, displayed score 0,
   and resulting score 5. These are preserved bug evidence, not intended rules.
3. The final event records displayed attempts left 1 alongside resulting status
   `lost` and attempt counter 8.
4. Game, event, and source records contain only the listed fields. Private fields
   are excluded even though the demonstration supplies extra keys.
5. The final summary reports `Private fields excluded: True` and
   `Snapshot unchanged after input mutations: True`.

JSON escapes emoji characters; the `Go HIGHER!` text remains readable. No data is
saved. The script is [scripts/demo_diagnostics.py](../scripts/demo_diagnostics.py).

For an additional gameplay check, run the app normally and reproduce the existing
bugs. The report form does not appear yet:

```powershell
.\.venv\Scripts\python.exe -m streamlit run app.py
```

After checking, explicitly confirm whether step 03 may be committed. Storage
implementation starts only after that confirmation and commit.

## Automated Verification

- Diagnostic tests use fixed incident fixtures to prove faithful capture without
  requiring future repaired game versions to retain today's bugs.
- AppTest checks compare recorded evidence to what the app actually displayed,
  verify persistence across reruns, and check clearing on new rounds.
- The separate known-bug suite continues to assert intended gameplay behavior
  and must still produce its seven documented failures on the original demo.

```powershell
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe -m pytest verification/known_bugs -q --tb=short
```

In a restricted environment, supply a project-local `--basetemp` directory for
pytest. The initial red run was recorded in the ignored `.venv/m2-03-red.txt`:
31 failures from the missing diagnostic implementation and event recording, with
no collection or environment errors in that recorded run.

After implementation, the ordinary suite passes all 65 tests (34 existing and
31 diagnostic checks). The known-bug suite still produces its seven intended
assertion failures. Results are in the ignored `.venv/m2-03-green.txt` and
`.venv/m2-03-known-bugs.txt`; the demonstration output is in `.venv/m2-03-demo.txt`.
Automated verification is complete. The user approved this checkpoint and
authorized committing step 03 before proceeding to storage.
