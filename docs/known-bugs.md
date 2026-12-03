# Tests and known bugs

## Run the tests

Install the development dependencies from the [walkthrough](mvp-demo.md#1-start-the-game). Run the ordinary suite with the virtual environment's Python.

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```

The original game deliberately retains the bugs below. The reproduction suite should report **seven assertion failures** on that game.

```powershell
.\.venv\Scripts\python.exe -m pytest verification/known_bugs -q --tb=short
```

For the Docker-backed workflow tests, set both [Docker image IDs](mvp-demo.md#docker-images). These tests use a fake provider, real Docker, and temporary loopback ports so a running demo can keep its preview. They submit reports, test candidates, play the private previews, submit feedback, and verify developer approval.

```powershell
$env:GGI_RUN_DOCKER_TESTS = '1'
.\.venv\Scripts\python.exe -m pytest tests/test_mvp_workflow.py tests/test_candidate_preview.py -q
```

The six successful report scenarios cover reversed hints, the exact **SUBMIT GUESS 👍** label, incorrect scoring, the eight-guess limit, immediate attempts-counter updates, and heading colors. The ordinary suite also checks how a model decline and a policy rejection appear to players and developers. Use the [live walkthrough](mvp-demo.md) to exercise OpenAI with a real API key.

## Reproduction cases

In Normal mode, open **Developer Debug Info** to find the secret. Start a new round for each case. The tests set the exact secrets shown below. For manual play, use any guess with the same relationship to your secret. To inspect the score after a guess, toggle **Show hint** to rerun the display without submitting again.

| Bug | Reproduce | Expected result |
| --- | --- | --- |
| Reversed hint | Guess 90 with secret 50, or guess 90 with secret 91. | The hint says **LOWER** for a high guess and **HIGHER** for a low guess. |
| Incorrect scoring | With secret 50, guess 90 once or six times. In a fresh round, guess 50 on the first try. | A wrong high guess deducts five points. Six wrong high guesses total ?30. A first-guess win gives 90 points. |
| Attempt count and banner | Submit seven wrong guesses in Normal mode, then check the final banner and when the game ends. | The round stays playable after guess seven and ends on guess eight. The final banner shows zero attempts. |

The exact cases live in [`verification/known_bugs/`](../verification/known_bugs/). A repair should address the requested behavior while the ordinary tests continue to pass. Approval records a decision for that candidate, so the original game can still reproduce these bugs.
