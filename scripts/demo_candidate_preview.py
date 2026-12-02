"""Play a locally validated candidate while this command is running."""

import argparse
import sys

from repair.previews import PreviewError, open_candidate_preview


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--investigation-id", required=True, help="The run ID of a validated AI investigation.")
    args = parser.parse_args()
    try:
        with open_candidate_preview(args.investigation_id) as preview:
            print(f"Open {preview.url} on this computer.", flush=True)
            print(f"Username: {preview.username}\nPassword: {preview.password}", flush=True)
            print("Press Ctrl+C to close the preview.", flush=True)
            preview.wait()
    except KeyboardInterrupt:
        print("Preview closed.")
        return 130
    except PreviewError as error:
        print(f"Preview failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
