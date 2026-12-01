# Local Investigation Worker

The worker runs separately from Streamlit. The game saves each new report and
its investigation job in one SQLite transaction. Players can continue playing
while the worker checks the queue.

## Run the worker

Start the game and the worker in separate PowerShell terminals from the project
folder.

```powershell
.\.venv\Scripts\python.exe -m streamlit run app.py --server.address 127.0.0.1
```

```powershell
.\.venv\Scripts\python.exe -m scripts.repair_worker
```

Both processes use `.local/reports.sqlite3`. The worker checks on startup,
processes eligible jobs in submission order, and checks again every two seconds
while idle. Press Ctrl+C to stop it. Use `--once` to recover expired claims,
handle at most one eligible job, and exit. An empty pass exits successfully.
Use `--database PATH` with a separate local database for worker tests.

The first reporting or worker session upgrades SQLite to schema v7. Older reports
stay in history as **Not queued**. Each new job defaults to two generation attempts.
To change the limit, set `GGI_MAX_REPAIR_ATTEMPTS` to an integer from 1 through 10
in the app's PowerShell terminal before launching Streamlit. Each report keeps
the limit that applied when it was submitted.

Use `--live` to enable paid investigations and owner-requested previews.
Live investigations use the written report, selected diagnostics, and pinned
game source. Reports submitted before the OpenAI notice stay local.
The live worker renews its 30-second lease every 10 seconds during an
investigation and commits the dispatch before contacting the provider.
One preview can be open at a time. The worker resumes queued investigations
after the preview closes. [Live setup and walkthrough](mvp-demo.md)

## Follow a job in the logs

The Streamlit terminal logs `queue.enqueued` when the report and job commit.
The worker terminal logs `queue.claimed`, `worker.received`, `queue.dispatched`,
and `queue.outcome` as applicable. Each line has timestamped metadata with
the report ID, so you can follow the same job across both terminals. Outcome
lines show both the worker result and the stored status, including `queued`
when a retry is scheduled. The worker also logs expired lease recovery and
ignored dispatch or outcome requests. Idle polls are quiet.

To see the actual frozen snapshot under `worker.received`, start the worker
with payload logging enabled.

```powershell
.\.venv\Scripts\python.exe -m scripts.repair_worker --show-payloads
```

This snapshot includes the secret number, guess history, and recorded hints.
Use this flag in a private local terminal. Routine logs show metadata and
outcomes. The worker logs no report descriptions, recovery code fields, or
lease tokens.

## Read investigation progress

Choose **Refresh reports** in **My reports** to see the latest status. The
history also updates during normal game interactions. The refresh button becomes
available once you close or submit an open draft.

| Status | What happened |
| --- | --- |
| Not queued | The report predates the investigation queue. |
| Queued | A worker can pick up the report when it is ready. |
| Investigating | A worker has claimed the job. |
| Simulation complete | The worker found a reversed hint in the frozen gameplay. This is a demo result. |
| Validated | The exact candidate passed validation and can be played from My reports. |
| Unsupported | The frozen gameplay did not contain a recognized reversed hint. |
| Failed | The worker exhausted its retries before starting generation. |
| Attempts exhausted | The worker used the job's generation budget without a successful result. |

Both report CLIs include `investigation_status` and `investigation_reason`
alongside the report's `received` receipt status. The reason is a short code
for a terminal outcome, or `null` while there is no outcome.

## Manual checkpoint

1. Start Streamlit with the worker stopped. Leave **Show hint** checked. Open
   **Developer Debug Info** to see the secret, then enter a different number
   in range. Check that the hint points the wrong way. Open **Report a bug**
   immediately and submit a description of the reversed hint.
2. Start **New Game**. Open and submit another report before entering any
   guesses. Both new reports should show **Queued** under **My reports**.
3. Start the worker in the second terminal. Select **Refresh reports** after a
   few seconds. The first report should show **Simulation complete**, and the
   second should show **Unsupported** with an explanation. Any reports you
   submitted before the schema upgrade should show **Not queued**.
4. Use the player report CLI to inspect either report by ID. If you already
   set up the developer inbox, inspect the same ID there and check that it shows
   the same progress plus the frozen snapshot.

   ```powershell
   .\.venv\Scripts\python.exe -m scripts.report_history --report-id YOUR_REPORT_ID
   .\.venv\Scripts\python.exe -m scripts.developer_inbox show YOUR_REPORT_ID
   ```

See the [architecture and UML diagrams](repair-architecture.md) for the job and
attempt lifecycle. Worker failure and lease recovery use controlled clocks and
fake adapters in `tests/test_repair_jobs.py`.
