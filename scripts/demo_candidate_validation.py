"""Validate the sample hint repair and print the saved evidence path."""

import sys

from repair.validation import ValidationError, validate_candidate
from repair.workspaces import WorkspaceError, open_candidate_workspace
from scripts.demo_candidate_workspace import hint_demo_replacements


def main() -> int:
    try:
        with open_candidate_workspace() as baseline:
            edits = hint_demo_replacements(baseline.path)
        evidence, path = validate_candidate(edits)
    except (OSError, UnicodeError, ValidationError, WorkspaceError) as error:
        print(f"Validation demo failed: {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    print(f"Pinned baseline {evidence.revision}")
    print(f"Runtime image {evidence.image_id}")
    for label, check in evidence.checks.items():
        cases = check.report.cases if check.report else ()
        passed = sum(case.outcome == "passed" for case in cases)
        failed = sum(case.outcome == "assertion_failure" for case in cases)
        print(f"{label}: {check.status}, {passed} passed, {failed} assertion failures")
    print(f"Verdict: {evidence.verdict}")
    print(f"Evidence: {path}")
    if evidence.reason:
        print(evidence.reason, file=sys.stderr)
    return 0 if evidence.verdict == "validated" else 1


if __name__ == "__main__":
    raise SystemExit(main())
