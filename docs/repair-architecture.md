# Repair Architecture and UML

This document tracks reporting, the developer inbox, the worker, and candidate preparation and checks.
The Mermaid blocks render as UML-style sequence and state diagrams in compatible
Markdown viewers, including GitHub. Keep them updated when those boundaries change.

## Implemented: reports and the developer inbox

Streamlit and the player CLI use `ReportService`, which resolves ownership from
private recovery codes. `ReportStore` owns report writes and schema initialization.
Reports and frozen diagnostics live in local SQLite. Schema v7 stores jobs,
attempts, validated candidate links, previews, feedback, and decisions.
Initialization upgrades earlier schemas in one transaction and leaves legacy
reports without jobs.

The developer CLI uses `DeveloperReportService` for authenticated cross-player
reads and explicit review writes. Its separate
credential file holds a SHA-256 hash of a randomly generated 256-bit developer key.
Authentication happens on every request, before opening SQLite. The inbox reads
v2 through v7 and includes investigation status with each report. The local account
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

## Implemented — Step 08 candidate source workspaces

A developer-controlled commit identifies the source and trusted tests for an
attempt. The exporter reads that commit's Git objects into a fresh temporary
directory and applies validated whole-file edits. The fixed demo prints the
review diff and removes the copy. The queue still runs its existing simulation.

```mermaid
sequenceDiagram
    actor Developer
    participant Demo as Workspace demo
    participant Exporter as Workspace exporter
    participant Git as Pinned Git objects
    participant Copy as Temporary source copy
    Developer->>Demo: Run the reversed-hint demo
    Demo->>Exporter: Open baseline for sample input
    Exporter->>Git: Read approved files at the pinned commit
    Exporter->>Copy: Write and yield baseline copy
    Demo->>Exporter: Close baseline and request candidate with replacement files
    Exporter->>Copy: Remove baseline copy
    Exporter->>Git: Read the same pinned tree
    Exporter->>Copy: Materialize a fresh candidate with validated edits
    Exporter-->>Demo: Workspace path, revision, and review diff
    Demo-->>Developer: Show proposed changes
    Demo->>Exporter: Exit workspace context
    Exporter->>Copy: Remove candidate copy
```

The [candidate workspace guide](candidate-workspaces.md) includes the manual
checkpoint.

## Implemented — Step 09 restricted candidate runner

The runner accepts a prepared workspace and an approved check set. It runs a
fixed pytest command in a local Linux container from the developer's pinned
image. The container receives the workspace read-only and gets bounded scratch
space, memory, CPU, process count, time, and output. The launcher reports the
outcome to its caller and removes the container.

```mermaid
sequenceDiagram
    participant Demo as Runner demo
    participant Workspace as Prepared source workspace
    participant Runner as Candidate runner
    participant Engine as Local Docker Desktop
    participant Check as Disposable Linux container
    Demo->>Workspace: Open pinned baseline or hint candidate
    Demo->>Runner: Prepared workspace and approved check set
    Runner->>Engine: Check local engine and pinned runtime image
    Runner->>Engine: Create container with read-only source and limits
    Engine->>Check: Run the fixed pytest command
    Check-->>Runner: Stream bounded output and process result
    Runner->>Engine: Remove the run container
    Runner-->>Demo: Return outcome and image identity
```

The [runner guide](candidate-runner.md) describes setup and the real-engine
checks.

## Implemented — Step 10 validation evidence

The validator pins the game and trusted tests to the fixture commit. It
checks both copies under one runner image, compares their results, and saves
the verdict in a host-owned JSON record. The candidate digest identifies the
exact validated copy.

```mermaid
sequenceDiagram
    participant Demo as Validation demo
    participant Validator as Host validator
    participant Runner as Restricted Docker runner
    participant Evidence as Local evidence record
    Demo->>Validator: Hint replacements and new regression
    Validator->>Validator: Prepare both copies and hash files and tests
    loop Ordinary suite, trusted hints, and new regression
        Validator->>Runner: Run the same check on baseline and candidate
        Runner-->>Validator: Docker exit status and structured pytest outcomes
    end
    Validator->>Validator: Compare test IDs and expected outcomes
    Validator->>Evidence: Save verdict, digests, runtime, and bounded logs
    Validator-->>Demo: Verdict and evidence path
```

See the [validation guide](candidate-validation.md) for the manual checkpoint.

## Step 11 — Opt-in AI proposal

The standalone demo sends a synthetic report and the pinned hint source to
OpenAI after the Docker preflight. The model proposes two files. The host checks
their paths and passes them to the existing validator. The demo links the
investigation record to the separate validation record.

```mermaid
sequenceDiagram
    participant Demo as Developer demo
    participant Runner as Docker preflight
    participant Model as OpenAI Responses
    participant Gate as Existing validation gate
    participant Record as Local evidence
    Demo->>Runner: Reproduce both pinned hint failures
    Runner-->>Demo: Confirm ready runner and structured results
    Demo->>Model: One request with synthetic evidence and pinned source
    Model-->>Demo: Structured finding and proposal
    Demo->>Gate: Submit the two approved replacements
    Gate-->>Demo: Verdict and validation evidence path
    Demo->>Record: Save model metadata, proposal, and verdict
```

See the [AI investigation guide](ai-investigation.md) for the live checkpoint.

## Step 12 — Private local preview

The foreground launcher checks the linked host records and rebuilds the
validated candidate. Caddy listens on the host loopback address and passes
authenticated requests to the game over an internal network. The game has
no published port and receives only a read-only copy of its workspace.

```mermaid
sequenceDiagram
    actor Player as Local player
    participant Launch as Preview launcher
    participant Evidence as Local investigation and validation
    participant Engine as Docker Desktop
    participant Gateway as Caddy gateway
    participant Game as Isolated Streamlit candidate
    Player->>Launch: Start with the validated investigation ID
    Launch->>Evidence: Verify verdict, revision, image, and workspace digest
    Launch->>Engine: Start the game and loopback gateway
    Launch->>Gateway: Check password protection and game readiness
    Launch-->>Player: Display the local URL and session password
    Player->>Gateway: Authenticate and play over HTTP and WebSocket
    Gateway->>Game: Forward requests without the password
    Player->>Launch: Press Ctrl+C
    Launch->>Engine: Remove session containers and networks
    Launch->>Launch: Remove the temporary workspace
```

See the [local preview guide](candidate-preview.md) for setup and the manual
checkpoint.

## Submission MVP

The live worker renews its lease while the host prepares, generates, and
validates a repair. A successful attempt links to the saved investigation and
candidate digest. The worker starts a requested preview only after the
original game authenticates its owner and records the request. The gateway
applies a runtime limit independently of the worker.

```mermaid
sequenceDiagram
    actor Player
    participant App as My reports
    participant Data as Local SQLite and evidence
    participant Worker as Live worker
    participant Preview as Private Docker preview
    participant Review as Developer CLI
    Player->>App: Submit a gameplay or UI report
    App->>Data: Save report, frozen snapshot, and job
    Worker->>Data: Claim and renew lease
    Worker->>Worker: Use the report text and validate a report-specific repair
    Worker->>Data: Publish exact validated candidate
    Player->>App: Start preview
    App->>Data: Check owner and request preview
    Worker->>Preview: Verify digest and start gateway
    Worker->>Data: Publish temporary credentials after health check
    Player->>Preview: Sign in and play
    Player->>App: Save feedback
    App->>Data: Bind feedback to exact preview and candidate
    Worker->>Preview: Close preview
    Review->>Data: Authenticate, inspect evidence, and record decision
```

See the [submission walkthrough](mvp-demo.md) for the live and repeatable checks.

## Commit boundaries

1. Developer CLI inbox, its tests, setup guide, and these diagrams.
2. Existing step 07: durable jobs, worker, fake adapters, and player progress.
3. Step 08: pinned source copies, path policy, review diffs, and the demo.
4. Step 09: restricted execution and a local Docker checkpoint.
5. Step 10: regression validation and local evidence.
6. Step 11: opt-in model proposal and validation evidence.
7. Step 12: foreground, password-protected localhost preview, with the saved
   validation record as the launch gate.

Each implementation step requires red-test evidence, focused and full checks,
a runnable manual checkpoint, and explicit user confirmation before committing
or starting the following step. The demo's three bug groups remain deliberately
present; future repairs change isolated candidates rather than the live demo.
