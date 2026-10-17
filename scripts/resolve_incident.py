"""Finish an incident whose run did not complete ("Finish incident"), or retry a failed indexing.

A REMEDIATING incident is validated if that never happened, then gets its customer reply, is resolved and
indexed. An approved fix that never ran goes back to waiting for a decision. A RESOLVED incident whose indexing
failed is indexed again.
"""

import argparse
import sys

from app.config import ConfigError
from app.database.engine import get_engine
from app.logging_setup import configure_logging
from workflow.resolution_workflow import ResolutionError, ResolutionOutcome, resolve_incident


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Reply to, resolve and index a validated incident.")
    parser.add_argument("--incident", required=True, help="e.g. INC-1001")
    return parser.parse_args()


def print_resolution(resolution: ResolutionOutcome) -> None:
    print(f"{resolution.incident_number} is now {resolution.final_status}")
    if resolution.note:
        print(resolution.note)
    if resolution.validation is not None:
        print(f"Validation: {'PASS' if resolution.validation.passed else 'FAIL'} (run {resolution.validation.run_id})")
    if resolution.reply_problems:
        print("No reply was sent. Problems:")
        for problem in resolution.reply_problems:
            print(f"  - {problem}")
    if resolution.reply:
        print(f"\nCustomer reply:\n\n{resolution.reply}\n")
    if resolution.indexing:
        print(f"Knowledge base: {resolution.indexing}")


def main() -> int:
    # Windows consoles default to a code page that cannot print the curly quotes the models often write.
    sys.stdout.reconfigure(encoding="utf-8")
    args = parse_args()
    configure_logging()
    try:
        resolution = resolve_incident(get_engine(), args.incident)
    except (ConfigError, ResolutionError) as error:
        print(error)
        return 1
    print_resolution(resolution)
    return 0


if __name__ == "__main__":
    sys.exit(main())
