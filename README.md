# Game Glitch Investigator

A player describes a bug in the number-guessing game. An AI proposes a fix from that report, selected gameplay details, and the pinned game source. Docker tests the fix, and the player tries it in a private preview. A developer can review the exact patch, test results, and player feedback before approving it for a future update.

**Start here ? [Run a repair from report to approval](docs/mvp-demo.md).**

## What I thought I was building

```mermaid
flowchart LR
    Submit["Submit a report"] --> Try["Try the preview"] --> Approve["Developer approves"]
    style Submit fill:#dbeafe,stroke:#1d4ed8,color:#172554
    style Try fill:#ede9fe,stroke:#6d28d9,color:#2e1065
    style Approve fill:#dcfce7,stroke:#15803d,color:#052e16
```

## What I actually built

```mermaid
flowchart TD
    Submit["Submit a report"] --> Queue["Save report and diagnostics in SQLite"]
    Queue --> Worker["Live worker claims the report"]
    Worker --> AI["OpenAI proposes a patch and regression test"]
    AI --> Validate["Docker tests baseline and candidate"]
    Validate -->|Passed| History["My reports"]
    Validate -->|Failed| History
    History -->|Validated repair| Gateway["Start an expiring, password-protected preview"]
    Gateway --> Try["Try the preview"]
    Try --> Feedback["Save player feedback"]
    Feedback -->|Resolved| Review["Review the diff, test results, and feedback"]
    Review --> Approve["Developer approves"]
    Approve --> History
    style Submit fill:#dbeafe,stroke:#1d4ed8,color:#172554
    style Try fill:#ede9fe,stroke:#6d28d9,color:#2e1065
    style Approve fill:#dcfce7,stroke:#15803d,color:#052e16
```

Approval records a decision for the tested candidate. The original game stays available so you can reproduce the bug.

## Run it

Use the [PowerShell walkthrough](docs/mvp-demo.md) to launch the game, configure the live worker, and try a repair. The live workflow uses Python 3.12, Windows Docker Desktop in Linux mode, and an OpenAI API key.

## Architecture

See [how the repair workflow fits together](docs/repair-architecture.md), including what the worker sends to OpenAI, how Docker validates a candidate, and how player and developer access work.

## Component demos

Run [the repair stages individually](docs/component-demos.md) to explore workspace export, Docker tests, live AI generation, and private previews.

## Tests

Use the [test guide and known bugs](docs/known-bugs.md) for the standard suite, expected failures in the original game, and the four Docker-backed repair scenarios.
