# Repair Architecture and UML

This document tracks the reporting, developer inbox, and worker boundaries.
The Mermaid blocks render as UML-style sequence and state diagrams in compatible
Markdown viewers, including GitHub. Keep them updated when those boundaries change.

## Implemented: reports and the developer inbox

Streamlit and the player CLI use `ReportService`, which resolves ownership from
private recovery codes. `ReportStore` owns report writes and schema initialization.
Reports and frozen diagnostics live in local SQLite. Schema v3 adds the job and
attempt tables. Initialization migrates v1 or v2 in one transaction and leaves
legacy reports without jobs.

The developer CLI uses `DeveloperReportService` for authenticated, read-only
cross-player access. It never constructs the writable `ReportStore`. Its separate
credential file holds a SHA-256 hash of a randomly generated 256-bit developer key.
Authentication happens on every request, before opening SQLite. The inbox reads
both v2 and v3 and includes investigation status with each report. The local account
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
        Service->>DB: Open mode=ro and check for v2 or v3
        Service->>DB: Select report fields and investigation progress
        DB-->>Service: Summary rows or report and snapshot
        Service->>DB: Close connection
        Service-->>CLI: Result or safe storage error
        CLI-->>Developer: Escaped JSON or concise error
    end
```

The [developer inbox guide](developer-inbox.md) covers setup and the manual check.
Developer inspection neither starts nor approves investigations. The web review
dashboard and approval/rejection decisions remain in Milestone 5.

## Implemented — Step 07 investigation queue

Streamlit and the separate Python worker share local SQLite. The worker checks
for eligible work and expired leases at startup and every two seconds while idle.
The player checks progress with **Refresh reports** or through normal game
interactions. See the [worker guide](repair-worker.md) for commands.

- The store inserts a new report and its initial job in one transaction. An identical
  submission retry returns the existing report/job; conflicting content retains
  the current rejection behavior. Existing M2 reports remain readable and are
  not backfilled into the queue, including when their submissions are retried.
- The worker atomically claims the oldest eligible job, reserves its attempt,
  and assigns a 30-second lease with a unique ownership token. SQLite checks
  ownership and expiry when the worker records dispatch or an outcome.
- Each job stores its generation limit at submission, with two attempts by
  default. The worker records dispatch before invoking the adapter. Failure
  or uncertainty after dispatch consumes that attempt, including a crash
  between the durable record and the call.
- A setup failure or expired pre-dispatch claim can reuse its reservation after
  two seconds, for up to two retries. The counter persists across restarts.
  Post-dispatch failures wait two seconds and reserve a new attempt within
  the remaining budget. The worker records terminal reasons for report views.
- The demo adapter recognizes reversed hints from saved events and marks other
  reports unsupported before dispatch. **Simulation complete** describes the
  orchestration result. Candidate validation arrives in step 10, provider-backed
  repair in step 11, and private previews in Milestone 4.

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
    App-->>Player: Confirm receipt and show progress
    Worker->>DB: Poll for due jobs and expired claims
    Worker->>DB: Recover expired claims and claim oldest ready job
    DB-->>Worker: Lease, ownership token, attempt reservation
    Worker->>Adapter: Check frozen hint evidence outside transaction
    alt Supported
        Worker->>DB: Check lease and record dispatch
        DB-->>Worker: Dispatch saved
        Worker->>Adapter: Simulate generation outside transaction
        Adapter-->>Worker: Simulation outcome or error
        Worker->>DB: Record outcome under valid ownership
    else Unsupported
        Worker->>DB: Record unsupported under valid ownership
    else Setup failure
        Worker->>DB: Record retry or terminal failure
    end
    Player->>App: Select Refresh reports
    App->>DB: Read owned report progress
    DB-->>App: Status and safe explanation
    App-->>Player: Progress or outcome
```

### Job and attempt lifecycle

The persisted job phase controls player progress. **Investigating** covers
both claimed and dispatched jobs. The attempt record stores dispatch time,
completion time, retry count, and outcome.

```mermaid
stateDiagram-v2
    [*] --> Queued: New report transaction
    Queued --> Claimed: Atomic lease and budget reservation
    Claimed --> Unsupported: Saved evidence falls outside demo scope
    Claimed --> Dispatched: Persist dispatch under current ownership
    Claimed --> Queued: Pre-dispatch failure or expiry, retries remain
    Claimed --> Failed: Pre-dispatch retry limit exhausted
    Dispatched --> SimulationComplete: Adapter succeeds
    Dispatched --> AttemptFailed: Failure or expired lease with uncertain result
    AttemptFailed --> Queued: Another generation attempt remains
    AttemptFailed --> Exhausted: Generation budget exhausted
    SimulationComplete --> [*]
    Unsupported --> [*]
    Failed --> [*]
    Exhausted --> [*]
    note right of Claimed
        Pre-dispatch retry count survives restart.
        Stale ownership cannot publish updates.
    end note
    note right of SimulationComplete
        Later candidate validation determines preview eligibility.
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
