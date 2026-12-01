# Private Local Candidate Preview

The preview reuses the files from a saved AI investigation with a `validated`
result. The launcher checks the linked validation record, rebuilds the
candidate from its pinned Git revision, and verifies its digest and exact
runtime image. Opening the preview makes no API calls.

Streamlit runs in Docker with read-only source, bounded scratch space, and an
isolated network. It receives only the exported candidate workspace. Caddy
publishes the preview on `127.0.0.1:8765` and requires the session password for
pages, assets, and WebSockets. It strips the authentication header before
passing requests to Streamlit. Keep the password in the terminal where the
launcher displays it.

## Manual checkpoint

1. **Set up PowerShell.** Start Docker Desktop in Linux container mode with
   Docker Engine 28 or later. Open PowerShell in the checkout that saved the
   investigation. Paste these two lines to
   download the gateway and select its local image ID. Keep the runtime
   image used by the validated investigation available in Docker.

   ```powershell
   docker --context desktop-linux pull caddy:2.11.9-alpine
   $env:GGI_PREVIEW_PROXY_IMAGE_ID = docker --context desktop-linux image inspect --format '{{.Id}}' caddy:2.11.9-alpine
   ```

2. **Open and play the fix.** Replace `RUN_ID` with the filename from the
   `Investigation` evidence path printed by the AI demo, leaving off
   `.json`. Run the command in the same PowerShell window.

   ```powershell
   .\.venv\Scripts\python.exe -m scripts.demo_candidate_preview --investigation-id RUN_ID
   ```

   Open the printed `http://localhost:8765` link and sign in with username
   `preview` and the printed password. Expand **Developer Debug Info** to see
   the secret. Make an in-range guess below it and check for **HIGHER**, or
   guess above it and check for **LOWER**. Press **Ctrl+C** in PowerShell and
   reload to verify the preview is closed. Each launch creates a fresh
   password. To test access without cached credentials, open a new private
   browsing window.

The foreground command owns one preview at a time. Starting it again while
the port is in use leaves the current session intact. The command also closes
the preview if the game stops responding. If the Docker daemon
stops responding during cleanup, the launcher reports the names of resources
it could not remove. Forced process termination or machine restart can leave
temporary resources. Automatic expiry and crash recovery are later work.
