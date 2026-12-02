# Component demos

Run these from the repository root in PowerShell after [setting up Python and Docker](mvp-demo.md#1-start-the-game). The isolated examples use the reversed-hint defect as a consistent sample.

| Stage | Command | Expected result |
| --- | --- | --- |
| Workspace | `python -m scripts.demo_candidate_workspace` | Show the candidate diff and remove its temporary workspace. Add `--keep-in FOLDER` to keep a copy. |
| Restricted runner | `python -m scripts.demo_candidate_runner` | The original fails two hint checks. The repaired copy passes both and passes its regression. |
| Validation | `python -m scripts.demo_candidate_validation` | Run six checks across the original and fix. Save the verdict and candidate digest under `.local/validation`. |
| Live AI hint demo | `python -m scripts.demo_ai_investigation --live` | Make one paid request for a synthetic hint report. Save accepted evidence under `.local/ai-investigations`. |
| Saved preview | `python -m scripts.demo_candidate_preview --investigation-id RUN_ID` | Open a validated candidate on localhost and print a temporary password. Use the investigation filename without `.json`. Press **Ctrl+C** to close the preview. |
| Simulated worker | `python -m scripts.repair_worker --once --database PATH` | Claim one report in your scratch database. Reversed hints can reach **Simulation complete**. Other reports can be **Unsupported**. |

Use the virtual environment's Python for these commands. Runner, validation, AI, and preview require the relevant [Docker image IDs](mvp-demo.md#docker-images). The live AI demo also requires an API key. Use a scratch database for the simulated worker so it doesn't claim reports intended for the live workflow.

For a saved preview, open the printed localhost URL and use username `preview`. The preview can use evidence from the hint demo or the live report workflow. When running the full app, start previews from **My reports**.

See [the test guide](known-bugs.md#run-the-tests) to verify the complete workflow across multiple bug reports.
