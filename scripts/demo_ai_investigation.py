"""Generate one AI hint repair from a synthetic report and validate it locally."""

import argparse
import os
import sys

from repair.ai_provider import OpenAIHintProvider
from repair.investigation import SYNTHETIC_HINT_REPORT, run_investigation


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="Allow one paid OpenAI request for the synthetic report.")
    if not parser.parse_args(argv).live:
        parser.error("Use --live to authorize the single OpenAI request.")
    try:
        record, path = run_investigation(SYNTHETIC_HINT_REPORT, OpenAIHintProvider(os.environ.get("OPENAI_API_KEY", "")))
    except OSError:
        print("Could not save the local investigation record.", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    print(f"Investigation: {record.status}")
    print(f"Evidence: {path}")
    if record.validation_evidence:
        print(f"Validation evidence: {record.validation_evidence}")
    if record.reason:
        print(record.reason, file=sys.stderr)
    return 0 if record.status == "validated" else 1


if __name__ == "__main__":
    raise SystemExit(main())
