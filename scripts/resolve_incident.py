"""Finish an incident whose last step did not complete, or retry a failed indexing.

A REMEDIATING incident with a passed validation gets its customer reply, is resolved and indexed. A RESOLVED
incident whose indexing failed is indexed again.
"""

import argparse
import sys

from app.config import ConfigError
from app.database.engine import get_engine
from workflow.resolution_workflow import ResolutionError, ResolutionOutcome, resolve_incident


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Reply to, resolve and index a validated incident.")
    parser.add_argument("--incident", required=True, help="e.g. INC-1001")
    return parser.parse_args()


def print_resolution(resolution: ResolutionOutcome) -> None:
    print(f"{resolution.incident_number} is now {resolution.final_status}")
    if resolution.reply_problems:
        print("No reply was sent. Problems:")
        for problem in resolution.reply_problems:
            print(f"  - {problem}")
    if resolution.reply:
        print(f"\nCustomer reply:\n\n{resolution.reply}\n")
    if resolution.indexing:
        print(f"Knowledge base: {resolution.indexing}")


def main() -> int:
    args = parse_args()
    try:
        resolution = resolve_incident(get_engine(), args.incident)
    except (ConfigError, ResolutionError) as error:
        print(error)
        return 1
    print_resolution(resolution)
    return 0


if __name__ == "__main__":
    sys.exit(main())
