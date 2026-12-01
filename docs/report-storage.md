# Durable Report Storage — M2, Step 04

This page documents the original step 04 SQLite schema. The internal storage
implementation is in [repair/storage.py](../repair/storage.py). Step 05 adds the
hash column and upgrades existing databases as described in [Player Report
Recovery](report-recovery.md). Step 07 adds the [investigation queue](repair-worker.md)
in SQLite v3. SQLite v6 also stores the validated artifact link, preview and
feedback state, and developer decisions. SQLite v7 records the AI submission
notice for new reports. [Local MVP](mvp-demo.md)

## Stored Data and Behavior

- A player record contains a generated UUID and UTC creation time. There are no
  passwords, recovery codes, or credential hashes in this step's schema.
- A report contains its own UUID, owner ID, submission ID, UTC creation time,
  description, optional expected behavior, a frozen diagnostic snapshot, and
  `received` status. Repair attempts and candidates are not stored yet.
- Description is required and limited to 2,000 characters; expected behavior is
  limited to 1,000. Surrounding whitespace is trimmed. Limits apply before
  trimming; whitespace-only expected behavior becomes an empty string.
- Owner and submission identifiers are nonempty strings of at most 128 characters.
  Generated player/report IDs are UUIDs; the later UI supplies a stable submission
  ID for each new report and reuses it on retries.
- An identical retry for the same owner and submission ID returns the original
  report, including its ID and creation time. JSON object-key order does not
  change equality. Changed report text or snapshot content produces
  `SubmissionConflictError`; the original report is unchanged.
- Different submission IDs represent distinct reports, even if their text matches.
  Different owners may use the same submission ID independently.

Snapshots must already match the supported version 1 allowlist and size limits.
Storage rejects missing fields, extra fields, oversized collections, malformed
data, and unsupported versions instead of silently rewriting frozen evidence.
The JSON is stored with deterministic key ordering. Retrieved snapshots are new
objects, independent of both the original inputs and other reads.

## Storage Diagram

```mermaid
erDiagram
    players ||--o{ reports : owns

    players {
        TEXT id PK "Generated player UUID"
        TEXT created_at "UTC creation time"
    }

    reports {
        TEXT id PK "Generated report UUID"
        TEXT owner_id FK "References players.id"
        TEXT submission_id "Identifies a submission and its retries"
        TEXT created_at "UTC creation time"
        TEXT description "Required, up to 2000 characters"
        TEXT expected_behavior "Optional text stored as an empty string when absent"
        TEXT snapshot_json "Frozen version 1 diagnostic snapshot"
        TEXT status "received"
    }
```

One player can own zero or more reports; every report belongs to exactly one
player. `PK` means primary key, and `FK` means foreign key.

The pair **`(owner_id, submission_id)` is unique**. Neither field is individually
unique: one player can submit multiple reports, and different players can use the
same submission ID. This constraint prevents repeated submissions from creating
duplicate reports. The repository also compares content to distinguish an
identical retry from a conflicting one.

## Storage Interface

`ReportStore(path=None, timeout=2.0)` initializes the database and uses a fresh,
closed-after-use connection for each operation. Its default location is
`.local/reports.sqlite3`, relative to the repository rather than the terminal's
working directory. Tests supply temporary database paths.

| Operation | Result |
| --- | --- |
| `create_player()` | New player ID and UTC creation time |
| `get_player(player_id)` | Player record, or `None` |
| `submit_report(owner_id=..., submission_id=..., description=..., snapshot=..., expected_behavior="")` | Newly saved or identical existing report |
| `get_report(owner_id, report_id)` | Full report including diagnostics, or `None` |
| `list_reports(owner_id)` | Newest-first summaries without diagnostic snapshots |

Queries are scoped to the supplied owner, but **an owner ID is not proof of
identity**. These methods must remain behind trusted internal callers until
step 05 derives ownership from a validated recovery code. No developer access
or player authentication is claimed by this step.

## Transactions, Errors, and Versions

Write operations use transactions. Checking an existing submission and inserting
a new one happen under the same write lock; a database uniqueness constraint on
owner plus submission ID also prevents duplicates across connections. Foreign-key
constraints prevent reports without a player. SQL values are parameterized.

The lock timeout defaults to two seconds and may be configured between zero and
five seconds. A lock timeout raises `StorageBusyError` with a retry message.
Other SQLite failures produce `StorageError` without exposing raw backend error
details. A failed transaction rolls back instead of returning a successful report.
Validation and conflicting submissions are separate `ValueError` subclasses.

Two independent version numbers are involved:

- **Database version:** SQLite `PRAGMA user_version = 1` identifies the table layout.
  Only a new/empty database is initialized. Unsupported versions, unversioned
  nonempty databases, and corrupt files are rejected without being reset.
- **Snapshot version:** `schema_version = 1` identifies the diagnostic packet.
  Storage now checks it before accepting a report; other snapshot versions are
  rejected explicitly. A future format requires deliberate reader/writer changes.

The database has no automatic expiry or deletion in this local milestone. Runtime
databases, SQLite journal files, and manual-check receipts are all excluded from
Git by the repository-root `/.local/` rule. No new dependencies were added.

## Manual Check Before Commit

From the repository root, run these **as separate commands**:

```powershell
.\.venv\Scripts\python.exe -m scripts.demo_report_storage save
.\.venv\Scripts\python.exe -m scripts.demo_report_storage check
```

The first process saves a sample report and prints its ID. The second opens the
database again, displays the report, retries the same submission, and tries a
conflicting retry. Confirm:

1. The loaded report ID matches the saved report ID, and status is `received`.
2. The description, expected behavior, and diagnostic snapshot survived the first
   process ending. The snapshot contains secret 50 and guess 90.
3. `Retry returned the same report and timestamp: True`.
4. `Reports for this player: 1`.
5. `Conflicting retry rejected: True` and `Original report unchanged: True`.

You may run `check` repeatedly; the count should stay at one. Repeating `save`
when a receipt already exists does not create another report or overwrite it.
The demonstration uses `.local/storage-demo/reports.sqlite3` and a receipt with
owner/report IDs. These IDs are for this internal demonstration, not login codes.
It does not touch the default application database.

To use a separate demonstration directory, give the same `--directory` argument
to both commands. The script is
[scripts/demo_report_storage.py](../scripts/demo_report_storage.py).

After your manual check, explicitly confirm whether step 04 may be committed.
Recovery-code implementation will begin only after that confirmation and commit.

## Automated Checks

The initial red run is recorded in ignored `.venv/m2-04-red.txt`: all 33 new
storage tests failed against the unimplemented repository, with no import or
environment failures. The tests use real temporary SQLite databases and cover
reopening, identical/conflicting retries, separate owners, concurrent connections,
validation, rollback, lock errors, and preservation of unsupported databases.

```powershell
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe -m pytest verification/known_bugs -q --tb=short
```

In a restricted environment, supply a project-local `--basetemp` for pytest.
The ordinary suite must pass and the known-bug suite must retain its seven
documented assertion failures. Automated checks do not replace the user's manual
confirmation before committing.

At the step 04 checkpoint, all 99 ordinary tests passed (65 prior checks and 34
storage checks). All seven known-bug checks failed for their documented reasons. Logs are
in ignored `.venv/m2-04-green.txt` and `.venv/m2-04-known-bugs.txt`. The separate-
process demonstration passed using `.venv/m2-04-demo`, leaving the default manual
demo directory available for the user's check. Its output is in
`.venv/m2-04-demo.txt`.

The user approved the step 04 checkpoint.
