# Candidate Validation

Step 10 validates the sample reversed-hint fix against fixture commit
`2f9ce884b6a3dad5c4a83cab3345118fae31022d`. The baseline keeps the original
game behavior. Both copies receive the same regression test and use the same
Docker image.

| Check set | Pinned baseline | Reversed-hint candidate |
| --- | --- | --- |
| Ordinary game and reporting tests | 190 pass | 190 pass |
| Trusted BUG-001 hint checks | 2 assertion failures | 2 pass |
| New hint regression | 1 assertion failure | 1 passes |

The host compares Docker's exit status with the structured results from pytest.
It checks that both copies ran the same test IDs and rejects missing, malformed,
empty, skipped, or errored results. The exporter and Docker launcher tests
remain in the ordinary host suite. A host-owned JSON record stores the verdict,
image ID, revision, per-check outcomes, bounded logs, and SHA-256 digests of
both copies and their test inputs. The exact candidate can match that record
only with the same revision, image ID, and file contents.

This records what the configured tests observed inside the sandbox. The
reporter and candidate run in the same test process. The live worker uses
the stable suite and a report-specific regression for new repairs. It
records the validated digest for the report preview. Existing hint repair
evidence retains the original six checks.
[Local workflow](mvp-demo.md)

## Manual checkpoint

With Docker Desktop running in Linux container mode, open **PowerShell** in
the project folder and run:

```powershell
docker --context desktop-linux build -t ggi-candidate-runner:step10 sandbox
$env:GGI_RUNNER_IMAGE_ID = docker --context desktop-linux image inspect --format '{{.Id}}' ggi-candidate-runner:step10
.\.venv\Scripts\python.exe -m scripts.demo_candidate_validation
```

Confirm the six results match the table, then check for `Verdict: validated`.
The demo prints the path to its `.local/validation/<run-id>.json` record. Open
that file to see the exact test outcomes and the candidate digest. The baseline
assertion failures are expected. An infrastructure error rejects the run.
