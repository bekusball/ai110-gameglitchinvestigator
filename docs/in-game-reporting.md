# In-game Bug Reports

Open **Report a bug** below the game at any time, including after a win or loss.
Describe what went wrong. You can also explain what you expected to happen.
The form attaches game state and recent gameplay from the moment you opened it.
If you keep playing, the open draft retains that earlier snapshot. Cancel the
draft and open a new report to capture a different moment.

**Received** confirms that the app saved your report to `.local/reports.sqlite3`
on this computer. New reports enter the local investigation queue. Use
**Refresh reports** in **My reports** to check progress when the
[worker is running](repair-worker.md). If saving fails, retry with the same
draft so the app can use the original submission ID and avoid duplicates.

## Returning to Your Reports

The first time you open a report, save the private code shown under **Save your
recovery code**. Enter it under **My reports** after reopening the game. Anyone
who has the code can see that history and submit reports under that identity.
The code has no expiration or reset flow. Close any open report draft before
switching to a different code.

## Retrieve Reports from PowerShell

From the project folder, list your reports or retrieve one by its report ID:

```powershell
.\.venv\Scripts\python.exe -m scripts.report_history
.\.venv\Scripts\python.exe -m scripts.report_history --report-id YOUR_REPORT_ID
```

Enter the same recovery code you use under **My reports**. The terminal hides
what you type. The command returns the same report details as the web UI in
JSON, including investigation progress. An empty history prints `[]`.

## Verify Reporting Locally

Start the game on this computer from the repository root in PowerShell:

```powershell
.\.venv\Scripts\python.exe -m streamlit run app.py --server.address 127.0.0.1
```

1. Play a round and open **Report a bug**. Save the displayed recovery code privately.
2. Try submitting an empty description. Check that an error appears and the draft remains open. Fill both fields and submit. Check that you see a report ID, **Received**, and the report under **My reports**.
3. Win or lose a round, then submit another report. Both reports should appear under the same history. Check that submitting without playing another turn leaves your game state alone.
4. Stop Streamlit, restart it with the same command, and refresh the browser. Enter your saved code under **My reports**. Both reports should reappear with their original text and IDs. Try an invalid code and check that the app displays an error without switching your active history.
5. Start a private browser window with no active code and open **Report a bug**. The new identity should have an empty history. Check that you can tab through the form, submit, and read its validation error using the keyboard.
6. Run both PowerShell retrieval commands above with the first code. Confirm the list contains the two report IDs shown in the web UI and that `--report-id` returns a single matching report. Try an invalid code and confirm the command shows an error.
