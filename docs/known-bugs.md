# Known Bugs Retained for the Repair Demo

Milestone 1 intentionally preserves these three player-reported bug groups. They are repair targets, not correct game rules. The automated checks assert the intended behavior and fail visibly on the demo; none is skipped or marked `xfail`.

## Reproduction Cases

| ID | Input / scenario | Intended behavior | Retained demo behavior |
| --- | --- | --- | --- |
| BUG-001 | Secret 91, guess 90 | Too Low; go HIGHER | Comparison is Too Low, but the displayed message says Go LOWER |
| BUG-001 | Secret 50, guess 90 | Too High; go LOWER | Comparison is Too High, but the displayed message says Go HIGHER |
| BUG-002 | Fresh Normal round, secret 50, first guess 90 | Score changes from 0 to -5 | Score changes to +5 because the incremented attempt counter is even |
| BUG-002 | Secret 50, six consecutive guesses of 90 | Score reaches -30 | Alternating +5/-5 changes leave the score at 0 |
| BUG-002 | Secret 50, first guess 50 | Win awards 90 points | Win awards 70 points; the counter offset and scoring formula both contribute |
| BUG-003 | Normal round, seven wrong guesses | One of the eight guesses remains | Game ends after seven real guesses because the counter starts at 1 |
| BUG-003 | The submission that ends the round | Banner shows zero attempts left | The pre-submit banner says Attempts left: 1 alongside Out of attempts |

The current app displays the direction message, not a separate Too High/Too Low label. The comparison outcome is available in the extracted game logic. No exceptions or console errors are expected for these bugs.

## Code and Reproduction Tests

| Bug | Code responsible | Correct-behavior checks |
| --- | --- | --- |
| BUG-001: reversed hints | [Hint message mapping](../logic_utils.py#L33) reverses the directions; [hint rendering](../app.py#L92) displays that message. | [Both hint directions](../verification/known_bugs/test_reported_bugs.py#L41) |
| BUG-002: incorrect scoring | [Wrong-guess scoring](../logic_utils.py#L47) rewards even-numbered high guesses. [Win scoring](../logic_utils.py#L44) subtracts an extra attempt; the [initial counter](../game_state.py#L18) and [increment before scoring](../game_state.py#L41) compound the first-win shortfall. | [First wrong guess](../verification/known_bugs/test_reported_bugs.py#L50), [six wrong guesses](../verification/known_bugs/test_reported_bugs.py#L56), [first-guess win](../verification/known_bugs/test_reported_bugs.py#L63) |
| BUG-003: attempt count and banner mismatch | [Round initialization](../game_state.py#L18) starts attempts at 1; the [loss threshold](../game_state.py#L49) ends the round early. The [banner](../app.py#L35) renders before [submission processing](../app.py#L70), leaving its count stale alongside the [game-over message](../app.py#L100). | [Eight real guesses](../verification/known_bugs/test_reported_bugs.py#L69), [banner agrees with game over](../verification/known_bugs/test_reported_bugs.py#L78) |

## Reproduce in the Game

1. Start `python -m streamlit run app.py`, select Normal, and open Developer Debug Info to see the random secret.
2. Submit a valid guess below or above that secret to observe the reversed direction.
3. For scoring, start a fresh round and choose a valid guess above the secret. If the secret is 100, start another round. Repeat the same high guess six times. The debug panel is rendered before submission, so toggle Show hint after a guess to refresh its displayed score without submitting another guess.
4. In a fresh round, guess the secret immediately to see the 70-point win.
5. In another fresh Normal round, submit the same valid wrong guess seven times. On the seventh submission, inspect both the attempts banner and the game-over message before triggering another rerun.

The automated checks inject secrets of 50 and 91 for exact reproduction. Manual play uses random secrets; no special production setting or seed control is added to the UI.

## Run the Two Test Suites

Install development dependencies:

```bash
python -m pip install -r requirements-dev.txt
```

Ordinary behavior tests:

```bash
python -m pytest -q
```

`pytest.ini` defaults discovery to `tests/`. These checks cover comparison, integer input, ranges, round isolation, session reruns, restart, difficulty changes, and UI wiring. A green result does not mean the demo is bug-free.

Explicit known-bug reproduction:

```bash
python -m pytest verification/known_bugs -q --tb=short
```

Expected on the M1 demo: **7 assertion failures, exit code 1**. The failures must match the table above; import errors, app exceptions, or different failures do not count as successful reproduction. These checks run the real Streamlit script through AppTest without opening a browser.

For a later candidate targeting only the hint bug:

```bash
python -m pytest verification/known_bugs -q -k bug_001
```

Run the ordinary suite and the checks for the reported bug against that candidate. Keep results for unrelated known defects visible, but do not require a hint-only repair to fix scoring and attempts too. First-win scoring overlaps BUG-002 and BUG-003: correcting only one contribution can improve the payout without fully satisfying the 90-point expectation.

## M1 Implementation and Evidence

- [logic_utils.py](../logic_utils.py) owns comparison, parsing, difficulty ranges, hint messages, and scoring.
- [game_state.py](../game_state.py) owns new rounds and submissions, with injectable randomness. The attempt counter deliberately starts at 1, including after restart.
- [app.py](../app.py) owns rendering and session persistence. It deliberately renders the attempts banner before processing a submission.
- Invalid, fractional, and out-of-range input no longer consumes attempts. Secrets remain integers. Restart and difficulty changes create a fresh round with cleared score/history and the selected range. Difficulty ranges themselves are unchanged.
- Before implementation, the three original comparison tests failed with `NotImplementedError`. The new shared-logic UI check also failed because the app used duplicate logic; the round tests failed against unimplemented transitions.
- The same seven known-bug checks produced their intended assertion failures both before and after the refactor. After implementation, all 34 ordinary tests passed.

Initial verification used Python 3.12.7, pytest 7.4.4, and Streamlit 1.37.1 from the existing Anaconda installation. The Windows `python` alias failed to launch; using the interpreter's full path worked. AppTest verification covers UI behavior, not visual layout or manual browser accessibility.

Final verification also used a fresh project-local `.venv` installed from `requirements-dev.txt`: Python 3.12.7, pytest 9.2.0, Streamlit 1.60.0, and Altair 4.2.2. The ordinary suite passed all 34 tests; the known-bug suite produced the same seven intended assertion failures; `pip check` found no broken requirements. AppTest uses a bounded 15-second timeout to accommodate cold imports in a fresh environment.

On this Windows checkout, use the prepared environment directly:

```powershell
.\.venv\Scripts\python.exe -m streamlit run app.py
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe -m pytest verification/known_bugs -q --tb=short
```
