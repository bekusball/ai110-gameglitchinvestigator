# Repair Architecture and UML

This document tracks the implemented boundaries and the agreed next step.
The Mermaid blocks render as UML-style sequence and state diagrams in compatible
Markdown viewers, including GitHub. Keep them updated when those boundaries change.

## Implemented: reports and the developer inbox

Streamlit and the player CLI use `ReportService`, which resolves ownership from
private recovery codes. `ReportStore` owns report writes and schema initialization.
Reports and frozen diagnostics live in local SQLite, currently schema version 2.

The developer CLI uses `DeveloperReportService` for authenticated, read-only
cross-player access. It never constructs the writable `ReportStore`. Its separate
credential file holds a SHA-256 hash of a randomly generated 256-bit developer key.
Authentication happens on every request, before opening SQLite. The local account
and filesystem are trusted; direct file access is outside this authentication boundary.

```mermaid
sequenceDiagram
    actor Developer
    participant CLI as Developer CLI
    participant Service as DeveloperReportService
    participant Credential as Local credential file
    participant DB as Reports SQLite
    Developer->>CLI: init (one-time setup)
    CLI->>Credential: Exclusively create key hash and flush
    Credential-->>CLI: Saved successfully
    CLI-->>Developer: Display generated key once
    Developer->>CLI: list or show report ID
    CLI->>Developer: Hidden key prompt
    Developer->>CLI: Developer key
    CLI->>Service: Read request with key
    Service->>Credential: Read and validate hash document
    Credential-->>Service: Stored hash
    Note over Service: Constant-time digest comparison
    alt Invalid credential or key
        Service-->>CLI: Authentication error
        CLI-->>Developer: Error only, no report data
    else Authenticated
        Service->>DB: Open mode=ro and check schema
        Service->>DB: Select allowed report fields
        DB-->>Service: Summary rows or report and snapshot
        Service->>DB: Close connection
        Service-->>CLI: Result or safe storage error
        CLI-->>Developer: Escaped JSON or concise error
    end
```

The [developer inbox guide](developer-inbox.md) covers setup and the manual check.
Developer inspection neither starts nor approves investigations. The web review
dashboard and approval/rejection decisions remain in Milestone 5.

## Planned: step 07 investigation queue

**Not implemented in the inbox commit.** Extend the same SQLite database and run
a separate Python worker. No external queue service is required for this local
milestone. Test the workflow with deterministic fake adapters before integrating
the real sandbox, validator, and AI provider in steps 09–11.

- Insert a new report and its initial job in one transaction. An identical
  submission retry returns the existing report/job; conflicting content retains
  the current rejection behavior. Existing M2 reports remain readable and are
  not backfilled into the queue, including when their submissions are retried.
- The UI returns after the transaction and shows progress in My reports. It does
  not wait for worker execution or a developer action.
- Claim work durably with an expiring lease and ownership token. Reserve the
  attempt budget atomically; stale workers cannot dispatch or publish results
  after a replacement claim has taken ownership.
- Default to two configurable generation attempts per report. Record dispatch
  durably before invoking generation; failure or uncertain completion after
  dispatch consumes that attempt. A crash in the gap before the actual call is
  conservatively counted as dispatched.
- Allow at most two infrastructure retries before dispatch for a reserved
  attempt. Persist the counter across worker restarts; exhausting it produces a
  clear failure rather than an unbounded requeue. Repeated infrastructure claims
  do not consume new generation attempts.
- On post-dispatch failure or expiry, retain the consumed attempt and permit a
  new attempt only within the remaining budget. Unsupported reports terminate
  without automatic retries. Record failures and exhausted budgets for players.
- A fake successful outcome demonstrates orchestration only. It cannot produce
  a validated artifact or preview eligibility. Real validation is step 10;
  provider-backed repair is step 11, and private previews begin in Milestone 4.

```mermaid
sequenceDiagram
    actor Player
    participant App as Streamlit and ReportService
    participant DB as Shared SQLite
    participant Worker as Separate worker process
    participant Adapter as Fake adapter initially
    Player->>App: Submit report
    App->>DB: Transaction: report plus unique initial job
    DB-->>App: Commit report and job, or return existing pair
    App-->>Player: Return immediately with report status
    Worker->>DB: Atomically claim job and reserve budget
    DB-->>Worker: Lease, ownership token, attempt reservation
    Worker->>DB: Verify ownership and durably record dispatch
    DB-->>Worker: Dispatch authorized within budget
    Worker->>Adapter: Process bounded attempt
    Adapter-->>Worker: Outcome or failure
    Worker->>DB: Record transition only if ownership is still valid
    Player->>App: Check My reports
    App->>DB: Read owned report progress
    DB-->>App: Status and safe explanation
    App-->>Player: Progress or outcome
```

### Planned job and attempt lifecycle

This diagram describes the control flow, not a committed database schema or
player-facing status vocabulary. Step 07 must turn it into tested transitions.

```mermaid
stateDiagram-v2
    [*] --> Queued: New report transaction
    Queued --> Claimed: Atomic lease and budget reservation
    Claimed --> Dispatched: Persist dispatch under current ownership
    Claimed --> Queued: Pre-dispatch failure or expiry, retries remain
    Claimed --> Failed: Pre-dispatch retry limit exhausted
    Dispatched --> ProcessingFinished: Adapter succeeds
    Dispatched --> Unsupported: Issue is unsupported
    Dispatched --> AttemptFailed: Failure or expired lease with uncertain result
    AttemptFailed --> Queued: Another generation attempt remains
    AttemptFailed --> Exhausted: Generation budget exhausted
    ProcessingFinished --> [*]
    Unsupported --> [*]
    Failed --> [*]
    Exhausted --> [*]
    note right of Claimed
        Pre-dispatch retry count survives restart.
        Stale ownership cannot publish updates.
    end note
    note right of ProcessingFinished
        Fake success is simulation only.
        Preview eligibility requires later validation.
    end note
```

## Commit boundaries

1. Developer CLI inbox, its tests, setup guide, and these diagrams.
2. Existing step 07: durable jobs, worker, fake adapters, and player progress.
3. Existing steps 08–11: candidate source separation, real execution isolation,
   trusted validation evidence, and bounded AI integration.

Each implementation step requires red-test evidence, focused and full checks,
a runnable manual checkpoint, and explicit user confirmation before committing
or starting the following step. The demo's three bug groups remain deliberately
present; future repairs change isolated candidates rather than the live demo.
