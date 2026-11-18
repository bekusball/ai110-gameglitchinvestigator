# Known Bugs Retained for the Repair Demo

The Milestone 1 demo intentionally preserves these three player-reported bug groups. They are repair targets, not correct game rules. The automated checks assert the intended behavior and fail visibly on the demo; none is skipped or marked `xfail`.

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

## Verify the Shared Logic Step

Install development dependencies with `python -m pip install -r requirements-dev.txt`.
Run `python -m pytest -q` for ordinary behavior tests. This step covers the shared
comparison, parsing, difficulty ranges, and basic UI wiring; round-state
extraction follows in the next commit.

Run `python -m pytest verification/known_bugs -q --tb=short` to reproduce the
reported defects through the app. All seven checks assert correct behavior and
are expected to fail on the demo. An import error, timeout, or app exception is
not an expected reproduction failure.

The tests inject secrets of 50 and 91 for deterministic reproduction. Manual
play uses a random secret visible in Developer Debug Info. The pre-submit debug
panel needs another rerun to display an updated score.
