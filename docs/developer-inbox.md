# Developer CLI Inbox

The local developer inbox provides read-only access to all player reports,
their investigation progress, and their frozen diagnostic snapshots. It also
records decisions about player-confirmed repairs.

## Set up a private developer key

From the repository root in PowerShell:

```powershell
.\.venv\Scripts\python.exe -m scripts.developer_inbox init
```

Save the displayed key privately. It is shown only once and starts with
`ggi_dev_`. Only its SHA-256 hash is stored in `.local/developer-key.json`, which
Git ignores. Initialization refuses to replace an existing credential and does
not create or migrate the report database. If saving the credential fails, no
key is displayed; remove an incomplete credential file before retrying.

This is one local developer identity. The computer account and filesystem are
trusted: the key protects the inbox service, not direct database access by
someone who already has filesystem access. It is separate from player recovery
codes and grants access to all stored reports. It has no expiration.

## Read reports

```powershell
.\.venv\Scripts\python.exe -m scripts.developer_inbox list
.\.venv\Scripts\python.exe -m scripts.developer_inbox show YOUR_REPORT_ID
```

Each command prompts for the developer key without displaying what you type.
Use an interactive terminal; the command refuses a fallback that echoes input.
Do not put the key in a command argument. Player recovery codes cannot unlock
the developer inbox.

`list` returns indented JSON with report ID, creation time, description, expected
behavior, receipt status, investigation status, and an outcome reason. Results
appear newest first (ID descending breaks timestamp ties). An
empty database returns `[]`. `show` adds the exact saved diagnostic snapshot,
including game state, recent events, and source revision/digest. These are the
values captured when the player opened the report, not the current game state.
Internal ownership identifiers and credential hashes are excluded. JSON escapes
terminal control characters and non-ASCII characters in player text.

The `status` field records receipt as `received`. `investigation_status` and
`investigation_reason` record the worker's progress and outcome. Reports saved
before the migration show `not_queued`. See the [worker guide](repair-worker.md).

The read commands open `.local/reports.sqlite3` in SQLite read-only mode.
The inbox supports schemas v2 through v7. Reporting and worker startup handle
initialization and migration.

Success returns exit code 0, input/authentication/storage failures return 1,
command syntax errors return 2, and cancellation at the key prompt returns 130.
Errors go to stderr; successful report JSON goes to stdout. Report output can
contain private player text and diagnostics, so share it deliberately.

## Review a confirmed repair

For a validated report, `show` includes the exact candidate digest, diff,
and validation results. Once the owner records **Resolved**, use one of
these commands.

```powershell
.\.venv\Scripts\python.exe -m scripts.developer_inbox approve YOUR_REPORT_ID
.\.venv\Scripts\python.exe -m scripts.developer_inbox reject YOUR_REPORT_ID
```

The CLI checks the saved validation and the live game source before recording
a decision. Repeating the same decision returns its original timestamp.
Approval saves a review record for that digest. [Submission walkthrough](mvp-demo.md)

## Recover a lost developer key

There is no way to retrieve the original key from its hash. From the repository
root, deliberately remove only the credential file and initialize a replacement:

```powershell
Remove-Item -LiteralPath .\.local\developer-key.json
.\.venv\Scripts\python.exe -m scripts.developer_inbox init
```

The previous key immediately stops working for future requests. Reports and
player recovery codes are unaffected. Do not delete the report database.

## Manual checkpoint

1. If you need reports, start the game and submit one through **Report a bug**:

   ```powershell
   .\.venv\Scripts\python.exe -m streamlit run app.py --server.address 127.0.0.1
   ```

2. In another terminal, run `init` and save the key. Run `init` again: it should
   refuse to overwrite the credential without displaying a replacement key.
3. Run `list` and enter the developer key. Confirm that existing reports appear,
   including reports from different players if present, without raw snapshots
   or ownership identifiers. The key should not echo while you enter it.
4. Copy a listed ID and run `show YOUR_REPORT_ID`. Confirm that the report text
   matches and the snapshot includes game state, events, and source identity.
5. Run `list` with an invalid key, then with a player recovery code. Both should
   report `Developer key is invalid.` without showing report data. Run `show
   missing` with the valid key and confirm `Report unavailable.`
6. Reopen the player history and confirm it still works with its recovery code.
   The game should still reproduce its documented bugs.

Automated verification:

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_developer_inbox.py -q
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe -m pytest verification/known_bugs -q --tb=short
```

The last command must still report the seven documented failures. It is separate
from the passing ordinary suite. See the [architecture and UML diagrams](repair-architecture.md)
for the inbox and the investigation queue.
