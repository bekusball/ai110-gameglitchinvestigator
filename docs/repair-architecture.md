# Repair architecture

## From report to decision

```mermaid
sequenceDiagram
    actor Player
    participant App as Streamlit and My reports
    participant DB as Local SQLite
    participant Worker as Repair worker
    participant AI as OpenAI
    participant Docker as Docker and preview gateway
    actor Dev as Developer
    Player->>App: Submit a report
    App->>DB: Save the report, snapshot, and job
    Worker->>DB: Claim the job
    Worker->>AI: Send report and pinned game source
    AI-->>Worker: Propose a patch and regression test
    Worker->>Docker: Test the baseline and candidate
    Worker->>DB: Record result and link evidence
    alt Candidate passes
        Dev->>App: Unlock dashboard and review evidence
        opt Developer tries the fix
            Dev->>App: Request and open review preview
            App->>DB: Queue developer preview
            Worker->>Docker: Start temporary preview
            Dev->>App: Stop review preview
        end
        Dev->>App: Approve or reject the candidate
        Player->>App: Request and open private preview
        App->>DB: Queue player preview
        Worker->>Docker: Start temporary preview
        Player->>App: Save feedback
        Note over Player,Dev: Feedback and decision can arrive in either order
        opt Player resolved and developer approved
            App-->>Player: Show Approved after refresh
        end
    else Candidate fails
        App-->>Player: Show the outcome in My reports
    end
```

## What the app stores

```mermaid
erDiagram
    REPORT ||--o| REPAIR_JOB : queues
    REPAIR_JOB ||--o{ REPAIR_ATTEMPT : records
    REPAIR_ATTEMPT ||--o| CANDIDATE_EVIDENCE : links
    REPAIR_ATTEMPT ||--o{ PREVIEW : serves
    REPORT ||--o| PLAYER_FEEDBACK : receives
    PREVIEW ||--o| PLAYER_FEEDBACK : identifies
    REPAIR_ATTEMPT ||--o| DEVELOPER_DECISION : reviews
```

SQLite stores the written report, submission notice version, frozen snapshot, job and lease, preview metadata, feedback, and decision. JSON files hold investigation and validation evidence. A candidate digest ties the review and preview to the exact validated files. Older databases migrate on app or worker startup.

## Boundaries worth knowing

- **AI input.** The live worker uses the player?s description and expected behavior, selected game state and up to six recent guess events, and the pinned game source. The report form explains that sharing before submission. Older reports without that notice stay local. Player and developer credentials stay outside the provider request.
- **Validation.** The model proposes changes to the three game files and a regression test. Docker runs the stable suite on the original and repaired copies. The same regression must fail by assertion on the original and pass on the repair. The standalone hint demo also checks both known hint directions.
- **Execution.** Test containers use a read-only workspace, bounded resources, and no network. A preview runs separately behind a loopback-only gateway. The candidate receives its workspace while the gateway handles the password. Player previews use the recovery code to authorize access in **My reports**. Developer previews use the developer key in **Settings**. Each role can access its own preview credentials.
- **Worker behavior.** A lease keeps an investigation claim valid during long runs. The live worker handles one investigation at a time and manages previews on a separate thread. A new report can reach **Validated** while an open preview stays playable. The developer and player still share one preview slot. The worker revokes credentials when a preview ends and retries interrupted cleanup after restart.
- **Outcomes.** A live report can be queued, investigating, validated, unsupported, failed, or out of attempts. The simulated hint mode produces a queue result without building a candidate. The developer can decide on a validated candidate before or after player feedback. A player sees **Approved** when they mark that exact fix **Resolved** and the developer approves it.

[Run the complete workflow](mvp-demo.md) ? [Try a stage on its own](component-demos.md) ? [Run the tests](known-bugs.md#run-the-tests)
