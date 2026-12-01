# Local MVP Walkthrough

Run this on one Windows computer with Docker Desktop in Linux container mode,
Docker Engine 28 or later, and an OpenAI API key with access to the model used
by the project. The original game is on port 8501. The private preview is on
port 8765 and closes when you stop it or when its 10-minute window ends.

## 1. Start the game and live worker

Open two PowerShell windows in the project folder. In the first window,
install the development requirements if needed, set the budget to one paid
attempt per newly submitted report, and start the game. Use a fresh database
filename for each walkthrough so the worker starts with an empty queue.
Use that same filename in all three windows.

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
$env:GGI_REPORT_DATABASE = '.local/mvp-demo.sqlite3'
$env:GGI_MAX_REPAIR_ATTEMPTS = '1'
.\.venv\Scripts\python.exe -m streamlit run app.py --server.address 127.0.0.1
```

In the second window, build the runtime image if it is missing and pull
Caddy if it is missing. Docker must be running before inspecting the images.

```powershell
docker --context desktop-linux build -t ggi-candidate-runner:step10 sandbox
docker --context desktop-linux pull caddy:2.11.9-alpine
```

Copy your API key to the clipboard. Paste this block in the second PowerShell
window and leave the worker running.

```powershell
& {
    $env:GGI_REPORT_DATABASE = '.local/mvp-demo.sqlite3'
    $env:GGI_RUNNER_IMAGE_ID = docker --context desktop-linux image inspect --format '{{.Id}}' ggi-candidate-runner:step10
    if ($LASTEXITCODE -ne 0) { return }
    $env:GGI_PREVIEW_PROXY_IMAGE_ID = docker --context desktop-linux image inspect --format '{{.Id}}' caddy:2.11.9-alpine
    if ($LASTEXITCODE -ne 0) { return }
    $env:OPENAI_API_KEY = (Get-Clipboard -Raw).Trim()
    .\.venv\Scripts\python.exe -m scripts.repair_worker --live
}
```

## 2. Report, play, and confirm

1. Open `http://127.0.0.1:8501`. With **Show hint** checked, expand
   **Developer Debug Info** and note the secret. Make an in-range guess
   above it and confirm the game says **HIGHER**, or guess below it and
   confirm it says **LOWER**.
2. Select **Report a bug**, describe the reversed hint, and submit. Save
   the recovery code and the report ID. In **My reports**, use **Refresh
   reports** until that report shows **Validated**. Check the worker
   terminal if it reports a failure.
3. Expand the validated report and select **Start preview**. Refresh
   reports again, open the private preview, and use username `preview`
   and the password displayed on the report. Use the preview's debug panel
   to find its new secret. Verify that a guess above it gets **LOWER**
   or a guess below it gets **HIGHER**.
4. Return to the original tab. Choose **Resolved** and save feedback.
   Refresh the preview tab to confirm access has closed.

To exercise a second live repair, submit a fresh report saying the submit
button has the wrong case and icon. Enter `The label should be exactly
SUBMIT GUESS 👍` as the expected behavior. In the new preview, confirm the
uppercase label and thumbs-up emoji, then click the button to make a guess.

## 3. Review the exact fix

In a third PowerShell window, run `init` once if you need a developer key.
Use your existing developer key if you already initialized the inbox.

```powershell
$env:GGI_REPORT_DATABASE = '.local/mvp-demo.sqlite3'
.\.venv\Scripts\python.exe -m scripts.developer_inbox init
.\.venv\Scripts\python.exe -m scripts.developer_inbox show REPORT_ID
.\.venv\Scripts\python.exe -m scripts.developer_inbox approve REPORT_ID
```

The review shows the candidate digest, diff, validation results, and player
feedback. The approval command prints the saved decision and the same digest.
Approval records your review. The live source stays available for replaying
the original bug. Stop the worker with **Ctrl+C** and clear the API key from
that PowerShell session with `Remove-Item Env:\OPENAI_API_KEY`.

## Repeatable checks

After setting the two image IDs as above, run this command to exercise the
report, worker, Docker validator, preview, feedback, and review together. It
uses a fake provider and an isolated database.

```powershell
$env:GGI_RUN_DOCKER_TESTS = '1'
.\.venv\Scripts\python.exe -m pytest tests/test_mvp_workflow.py -q
```

The Docker-backed test covers four reports. Each case submits the player's
actual text, runs a regression on the original and the candidate, plays
the private preview, saves feedback, and records a developer decision.

| Report | What the player verifies |
| --- | --- |
| Reversed hint | A wrong guess gets a hint pointing toward the secret. |
| Submit button | The exact label is **SUBMIT GUESS 👍**, and the button submits a guess. |
| Scoring | A wrong high guess deducts five points. |
| Attempt limit | Normal remains playable after seven wrong guesses and ends on guess eight. |

Verification for this rebuild passed all four cases with a fake provider and
real Docker. The live-provider checkpoint for the hint and button cases
still needs an API key.
The worker keeps reports submitted before the sharing notice local. The MVP
runs one local worker and one active preview. **Still broken** records the
player's outcome and ends the flow for that report.
