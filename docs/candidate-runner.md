# Local Candidate Runner

The runner executes predefined pytest checks in disposable Linux containers on
Windows Docker Desktop. It reads the temporary source copy from step 08 and
returns the image ID, elapsed time, bounded output, and the process result.
The queue still uses its simulated adapter. Step 10 adds a separate
[validation demo](candidate-validation.md) with the full game and reporting suite.

## Build and pin the runtime

Start Docker Desktop in Linux container mode. Run these commands from the
project folder in PowerShell.

```powershell
docker --context desktop-linux build -t ggi-candidate-runner:step09 sandbox
$env:GGI_RUNNER_IMAGE_ID = docker --context desktop-linux image inspect --format '{{.Id}}' ggi-candidate-runner:step09
```

Keep that full `sha256:` image ID for the checks you want to compare. The image
build installs the pinned Streamlit, Altair, and pytest versions in Python 3.12.
The runner uses the local Windows named pipe directly. An empty temporary Docker
client configuration keeps the developer's saved proxy settings out of the
container. Builds may download packages. Check runs use the chosen local image.

## Manual checkpoint

```powershell
.\.venv\Scripts\python.exe -m scripts.demo_candidate_runner
```

1. Check that **Baseline trusted hints** reports two failures for reversed hints.
2. Check that **Candidate trusted hints** reports two passes and **Candidate
   regression** reports one pass. All three runs should show the same image ID.
3. Verify the runtime restrictions and cleanup against the local engine.

   ```powershell
   $env:GGI_RUN_DOCKER_TESTS = '1'
   .\.venv\Scripts\python.exe -m pytest tests/test_candidate_runner.py -q
   Remove-Item Env:\GGI_RUN_DOCKER_TESTS
   ```

The real-engine tests check source and host file access, the container
environment, networking, and the effective CPU, process, memory, swap, and
scratch limits. They also check cleanup after a timeout, an output flood, and an
out-of-memory stop. The ordinary host suite skips these four tests until you
enable them.

## Runtime behavior

Each run gets a read-only source mount and root filesystem, a 64 MiB scratch
mount, a non-root user, and an isolated network with only loopback. The
container gets one CPU, 768 MiB of memory with swap disabled, and a 64-process
limit. The attached test command has a 60-second wall-clock limit and 64 KiB of
combined output. Returned text escapes terminal control characters.

The runner reads the test process exit code from Docker. A timeout, output
overflow, memory stop, or infrastructure error gets its own status. The runner
removes the named container when the check finishes or is interrupted. If
Docker is unreachable during cleanup, the error supplies that container name.
Once the engine is back, inspect it and remove that specific container.

The step 09 smoke demo uses the trusted BUG-001 cases and the candidate's new
regression. The step 10 validation demo also requires the 190 pinned game and
reporting tests and uses the updated image with the pytest evidence reporter.
