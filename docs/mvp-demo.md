# Run a repair from report to approval

## Prerequisites

The full demo needs Windows because the live worker connects to Docker through a Windows named pipe. The game itself can run on macOS.

- **Windows PowerShell** with two windows open at the repository root, one for the game and one for Docker setup and the worker.
- **Python 3.12** available through the Windows Python launcher. Check with `py -3.12 --version`.
- **Docker Desktop** running in Linux container mode with Docker Engine 28 or later and the `desktop-linux` context.
- **An OpenAI API key** with access to the configured model. Enter it in the worker window when prompted. Live investigations use the paid API.

## 1. Start the game

Use a fresh database filename for each walkthrough. Set the same filename in every PowerShell window so the app, worker, and developer inbox share the same reports.

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
$env:GGI_REPORT_DATABASE = '.local/mvp-demo.sqlite3'
$env:GGI_MAX_REPAIR_ATTEMPTS = '1'
.\.venv\Scripts\python.exe -m streamlit run app.py --server.address 127.0.0.1
```

## 2. Set up Docker and start the live worker

Open a second PowerShell window at the repository root. Run this entire section in that window.

### Docker images

Build the runner and pull the preview gateway on the first run. Skip either command if its image tag is already available locally.

```powershell
docker --context desktop-linux build -t ggi-candidate-runner:v1 sandbox
docker --context desktop-linux pull caddy:2.11.9-alpine
```

In the same window, set both image IDs before starting the worker. Use the same database path as the game.

```powershell
$env:GGI_RUNNER_IMAGE_ID = docker --context desktop-linux image inspect --format '{{.Id}}' ggi-candidate-runner:v1
$env:GGI_PREVIEW_PROXY_IMAGE_ID = docker --context desktop-linux image inspect --format '{{.Id}}' caddy:2.11.9-alpine
$env:GGI_REPORT_DATABASE = '.local/mvp-demo.sqlite3'
$env:OPENAI_API_KEY = [System.Net.NetworkCredential]::new('', (Read-Host 'OpenAI API key' -AsSecureString)).Password
.\.venv\Scripts\python.exe -m scripts.repair_worker --live
```

## 3. Report, play, and confirm

Wait for the worker to print **Repair worker polling for live investigations** before submitting a report.

1. Open `http://127.0.0.1:8501`. To reproduce reversed hints, enable **Show hint**, find the secret in **Developer Debug Info**, and make an in-range guess above or below it. Note the wrong direction.
2. Choose **Report a bug**. Describe what happened and what you expected. The submission notice explains which report details are sent to OpenAI. Save your recovery code and report ID after submitting.
3. In **My reports**, choose **Refresh reports** until the report shows **Validated**. Choose **Start preview**, then refresh again for the link and password. Sign in with username `preview`. The preview runs at `http://localhost:8765` and expires after 10 minutes.
4. Try the same behavior in the preview. A guess above its secret should say **LOWER**. A guess below it should say **HIGHER**. Return to the original game and save **Resolved** or **Still broken**. Saving feedback closes the preview.

You can submit a second report while a preview is open. The worker can validate it while you play. Close the first preview before starting the next one.

For a second live case, submit a new report asking for the exact button label **SUBMIT GUESS 👍**. Check both the text and emoji in the preview, then use the button to make a guess.

To return on another visit, enter your saved recovery code in **My reports** and choose **Restore report history**. The code only opens your own reports. You can also use `python -m scripts.report_history` with the same database and recovery code.

## 4. Review the fix

Run `init` once from the repository root if you need a developer key. Save the displayed key privately.

```powershell
.\.venv\Scripts\python.exe -m scripts.developer_inbox init
```

1. Turn on **Developer dashboard** at the bottom of **Settings** and enter your developer key. Clear **Validated only** to include other reports. Rejected and non-validated rows are dimmed.
2. Select a report to see its attempts, diff, and checks under **More info**. To try the candidate, choose **Start review preview**, then **Refresh dashboard** for the link and password. The developer and player share one preview slot. Choose **Stop review preview** when finished.
3. Choose **Approve** or **Reject**. Either decision can be made before or after player feedback. The player sees **Approved** in **My reports** once they save **Resolved** for that same fix and the developer approves it. Closing the dashboard signs you out.

For terminal review, use the same database path and run `python -m scripts.developer_inbox` with `list`, `show REPORT_ID`, `approve REPORT_ID`, or `reject REPORT_ID`. Approval records a decision for a future update.

If you lose the developer key, rename `.local/developer-key.json` and run `init` to create a new one. Report history stays available.

Stop the worker with **Ctrl+C**. Clear the key from that PowerShell window with `Remove-Item Env:\OPENAI_API_KEY`. For a repeatable run without a paid API request, see [the test guide](known-bugs.md#run-the-tests).
