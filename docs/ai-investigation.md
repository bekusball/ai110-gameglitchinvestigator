# Live Hint Investigation Demo

The demo asks OpenAI for a proposal for one synthetic reversed-hint report.
It sends the two frozen hint observations and the pinned `logic_utils.py` as
input. The queued worker still uses simulation. The demo does not read the
player report database.

The command checks the API key and runs the two trusted baseline hint cases
first. This catches an unavailable Docker engine or an image missing the test
reporter before making a paid call. Once preflight passes, it sends one
Responses API request to GPT-6.1 Terra with a 45-second client timeout and an
output cap of 4,096 tokens. There are no automatic retries.

The proposed game file and regression test must match the two approved paths.
The existing Docker validator runs all six check sets and records the outcome.
The accepted file contents, provider response ID when available, and path to
the validation evidence are saved in a local JSON record under
`.local/ai-investigations/`. Failed runs also save a reason. The API key is
used only for the HTTPS request and is excluded from Docker and workspace Git
commands.

## Manual checkpoint

1. **Set up your PowerShell session.** Start Docker Desktop in Linux container
   mode and open **PowerShell** in the repository folder. Build the step 10
   image if you haven't already. [Validation image setup](candidate-validation.md#manual-checkpoint)

   Paste this whole block. When prompted, copy your API key from the OpenAI
   dashboard, return to PowerShell, and press **Enter**. The block reads the
   key from the clipboard without displaying it.

   ```powershell
   & {
       $env:GGI_RUNNER_IMAGE_ID = docker --context desktop-linux image inspect --format '{{.Id}}' ggi-candidate-runner:step10
       if ($LASTEXITCODE -ne 0) { return }
       $null = Read-Host "Copy your OpenAI API key now, then press Enter"
       $env:OPENAI_API_KEY = (Get-Clipboard -Raw).Trim()
   }
   ```

2. **Run and verify the demo.** In the same PowerShell window, run:

   ```powershell
   .\.venv\Scripts\python.exe -m scripts.demo_ai_investigation --live
   ```

   Look for `Investigation: validated` and the two evidence paths. In the
   validation record, confirm 190 ordinary tests pass on both copies and the
   trusted hint checks and generated regression fail on the baseline but pass
   on the candidate. Each invocation authorizes one paid request.

If you see HTTP 429, the demo reports the rate, credit, or quota cause when
OpenAI supplies a recognized error code. Wait before retrying a rate limit.
For a credit or quota error, review the billing and limits for the API key's
project or organization. [OpenAI API error codes](https://developers.openai.com/api/docs/guides/error-codes)

When finished, clear the key from this terminal with
`Remove-Item Env:\OPENAI_API_KEY` if you set it just for the demo. Account
setup is covered by the [OpenAI API quickstart](https://developers.openai.com/api/docs/quickstart).
