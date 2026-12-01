# Player Report Recovery

Step 05 adds a private recovery code for each player. A player can use the
same code to retrieve all their saved reports after restarting the app. See
[in-game reporting](in-game-reporting.md) for how players use their code.

`ReportService.create_identity()` generates 32 random bytes using Python’s
`secrets` module. It returns the code as `ggi_` followed by 64 hexadecimal
characters. SQLite stores only the code’s SHA-256 hash. Recovery accepts
surrounding whitespace, such as a newline pasted along with the code.

The reporting service checks the code before accepting a submission or reading
report history. It derives the owner from the matching hash. Another player’s
report and a missing report both produce the same unavailable result. Player
responses include the report ID, timestamp, description, expected behavior,
receipt status, and investigation progress. The diagnostic snapshot stays in internal storage. The submission
service rejects recovery-code-shaped text in report fields and recorded hints,
so accidentally pasting a code does not save it in a report.

Codes do not expire in this local milestone. A player needs to keep their code
to recover their history. There is no reset or replacement flow.

## Database Upgrade

Version 2 added an optional `recovery_code_hash` column on `players` and a unique
index for the hashes. Existing players and reports survive. Demo players
created before codes existed retain a null hash and remain accessible through
internal storage. Those records cannot be recovered through the player service.
The current storage upgrades v1 or v2 databases to v3 in one transaction and
preserves legacy identities and reports. Version 3 adds the
[investigation queue](repair-worker.md). The diagnostic snapshot format remains
version 1.

## Manual Check Before Commit

Run from the repository root in PowerShell:

```powershell
.\.venv\Scripts\python.exe -m scripts.demo_report_recovery
```

The demo saves one report for each of two players, then opens the database with
a new service instance. Confirm that all seven checks print `True`. Each code
should recover its own report, the second code should be denied access to the
first player’s report, and SQLite should contain the two hashes without either
plaintext code. The demo removes its temporary database when it finishes.

Review the checkpoint and explicitly confirm before committing step 05.
