"""Show the fixed hint checks running in the local candidate sandbox."""

from io import TextIOWrapper
import sys

from repair.runner import CheckResult, CheckSet, RunnerError, run_candidate
from repair.workspaces import WorkspaceError, open_candidate_workspace
from scripts.demo_candidate_workspace import hint_demo_replacements


def _show(label: str, result: CheckResult) -> None:
    print(f"{label} | {result.status} | {result.elapsed_seconds:.1f}s | {result.image_id}", flush=True)
    if result.output:
        print(result.output.rstrip())
    if result.reason:
        print(result.reason, file=sys.stderr)


def main() -> int:
    if isinstance(sys.stdout, TextIOWrapper):
        sys.stdout.reconfigure(encoding="utf-8")
    try:
        with open_candidate_workspace() as baseline:
            print(f"Pinned baseline {baseline.revision}")
            replacements = hint_demo_replacements(baseline.path)
            before = run_candidate(baseline, CheckSet.TRUSTED_HINT)
            _show("Baseline trusted hints", before)
            if before.status != "exited" or before.exit_code != 1 or "2 failed" not in before.output:
                print("Expected two hint failures on the pinned baseline.", file=sys.stderr)
                return 1
        with open_candidate_workspace(replacements) as candidate:
            trusted = run_candidate(candidate, CheckSet.TRUSTED_HINT)
            _show("Candidate trusted hints", trusted)
            if trusted.status != "exited" or trusted.exit_code != 0 or "2 passed" not in trusted.output:
                return 1
            regression = run_candidate(candidate, CheckSet.REGRESSION)
            _show("Candidate regression", regression)
            if regression.status != "exited" or regression.exit_code != 0 or "1 passed" not in regression.output:
                return 1
    except (OSError, UnicodeError, WorkspaceError, RunnerError) as error:
        print(f"Candidate runner demo failed: {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
