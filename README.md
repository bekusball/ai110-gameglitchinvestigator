# Game Glitch Investigator

An AI-assisted game repair system that lets players report gameplay bugs, try candidate fixes, and submit verified repairs for developer review without writing or modifying code.

**Status — local reporting, a developer inbox, and a playable repair demo.** Players can save bug reports and recover their history with a private code. Developers can inspect frozen diagnostics and run a standalone AI investigation for reversed hints. A validated demo fix can be played through a password-protected localhost preview.

## The Idea

When a player encounters broken game logic or unexpected state, they should be able to describe the problem from inside the game. AI investigates the report using relevant diagnostic context and authorized source code, creates a regression test, and proposes a fix.

If automated checks pass, the player receives a temporary private preview to try the repaired game. A confirmed fix goes to the developer with the code changes, test evidence, and player feedback. The developer decides whether to integrate it.

## Who It Is For

- **Players:** Report problems and verify candidate fixes through the game interface, without managing code.
- **Developers:** Review proposed repairs and supporting evidence, then approve or reject them while retaining control over integration and releases.

## Planned Workflow

1. **Report:** The player describes the bug in an accessible in-game form. Relevant diagnostic context is captured automatically, excluding sensitive information.
2. **Investigate:** AI examines the report, game state, and authorized source code to identify a probable cause.
3. **Test and repair:** AI creates a regression test, implements a candidate patch, and runs regression and existing automated tests. If it cannot produce a validated candidate, the system explains why.
4. **Preview:** A passing candidate is deployed in isolation to an access-controlled, temporary playable URL.
5. **Verify:** The player marks the issue as resolved or provides feedback. Unresolved reports can receive another repair attempt within a fixed limit.
6. **Review:** Confirmed candidates appear in an authenticated developer dashboard with the report, code diff, test results, preview, and player feedback. The developer approves or rejects the repair.

## MVP Scope and Boundaries

- Support one source-integrated game, focused on gameplay logic and state-management bugs.
- Keep candidate changes separate from the live game throughout the repair process.
- Limit automated repair attempts per report.
- Isolate candidate execution and preview deployments.
- Give the AI only authorized access, without unrestricted infrastructure or secret access.
- Require developer approval before integration, with no automatic merging or production deployment.

Repairing arbitrary external games, multiplayer synchronization, network infrastructure bugs, UI redesign, new gameplay features, and multi-game support are outside the initial scope.

## What Success Looks Like

A nontechnical player can report a supported bug, receive a tested playable candidate or a clear failure explanation, and confirm whether the issue is fixed. Confirmed candidates reach the developer with enough evidence to make a review decision, while the original live game remains unchanged.

We plan to track:

- The percentage of supported reports that produce validated candidates.
- The percentage of candidate fixes confirmed by players.
- The percentage of submitted fixes approved by developers.
- Time from bug submission to playable candidate.
- The percentage of approved fixes that introduce regressions.

## Run the Current Game

Install dependencies:

```bash
pip install -r requirements.txt
```

Start the Streamlit game:

```bash
python -m streamlit run app.py --server.address 127.0.0.1
```

Install development dependencies and run the ordinary behavior tests:

```bash
python -m pip install -r requirements-dev.txt
python -m pytest -q
```

Reproduce the intentionally retained bugs separately:

```bash
python -m pytest verification/known_bugs -q --tb=short
```

The known-bug suite is expected to report **7 failures** on this demo. See [known bugs and reproduction steps](docs/known-bugs.md) for the intended behavior and how these checks will validate future repairs.

Use **Report a bug** below the game. Save the private recovery code to open your history under **My reports** or retrieve it from the terminal with `python -m scripts.report_history`. See the [reporting guide and manual checkpoint](docs/in-game-reporting.md).

Milestone 2 also includes runnable demonstrations for [diagnostic snapshots](docs/diagnostic-snapshots.md), [report storage](docs/report-storage.md), and [private recovery codes](docs/report-recovery.md).

For developer access, run `python -m scripts.developer_inbox init` once, save the generated key, then use `python -m scripts.developer_inbox list` or `python -m scripts.developer_inbox show REPORT_ID`. See the [developer inbox guide](docs/developer-inbox.md).

Run `python -m scripts.repair_worker` in a separate terminal to process queued investigations. Select **Refresh reports** in **My reports** to check the results. See the [worker setup and manual checkpoint](docs/repair-worker.md) and [repair architecture with UML diagrams](docs/repair-architecture.md).

Run `python -m scripts.demo_candidate_workspace` to inspect a sample reversed-hint fix against the pinned source. See the [workspace guide and manual checkpoint](docs/candidate-workspaces.md).

The restricted candidate runner checks the sample fix in local Docker Desktop. Build the runtime image and run the [runner demo and isolation checks](docs/candidate-runner.md).

The [validation demo](docs/candidate-validation.md) compares the pinned baseline and the sample fix, then saves the verdict and test evidence as local JSON.

The [opt-in AI investigation demo](docs/ai-investigation.md) asks OpenAI for a repair based on a synthetic hint report and checks the proposal with that same validator.

The [private preview demo](docs/candidate-preview.md) lets you play a saved, validated AI fix on the same computer and closes the preview when you stop the command.
