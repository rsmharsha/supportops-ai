"""Approve or reject the fix proposed for an incident. Approving applies the fix and validates it.

Stands in for the Approve / Reject buttons until the Streamlit dashboard exists.
"""

import argparse
import sys

from sqlalchemy.exc import OperationalError

from app.config import ConfigError
from app.database.engine import get_engine
from app.logging_setup import configure_logging
from scripts.resolve_incident import print_resolution
from workflow.remediation_workflow import DecisionError, DecisionOutcome, decide_action


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Approve or reject the proposed fix for an incident.")
    parser.add_argument("--incident", required=True, help="e.g. INC-1001")
    decision = parser.add_mutually_exclusive_group(required=True)
    decision.add_argument("--approve", action="store_true")
    decision.add_argument("--reject", action="store_true")
    parser.add_argument("--by", required=True, help="Who decides, e.g. your name")
    parser.add_argument("--note", required=True, help="Why")
    parser.add_argument(
        "--customer-confirmed", action="store_true", help="The customer confirmed the change was unintended"
    )
    parser.add_argument("--confirmation-note", help="How and when the customer confirmed")
    return parser.parse_args()


def print_outcome(outcome: DecisionOutcome) -> None:
    decision = "approved" if outcome.approved else "rejected"
    print(f"{outcome.incident_number}: fix {decision}, incident is now {outcome.final_status}")
    if outcome.remediation_result is not None:
        print(f"Fix: {outcome.remediation_result.message}")
    if outcome.validation is not None:
        print(f"Validation: {'PASS' if outcome.validation.passed else 'FAIL'} (run {outcome.validation.run_id})")
        for check in outcome.validation.checks:
            mark = "ok  " if check.passed else "FAIL"
            print(f"  {mark} product {check.product_id} at warehouse {check.warehouse_id}: {check.message}")
    if outcome.resolution is not None:
        print()
        print_resolution(outcome.resolution)


def main() -> int:
    # Windows consoles default to a code page that cannot print the curly quotes the models often write.
    sys.stdout.reconfigure(encoding="utf-8")
    args = parse_args()
    configure_logging()
    try:
        outcome = decide_action(
            get_engine(),
            args.incident,
            approve=args.approve,
            decided_by=args.by,
            decision_note=args.note,
            customer_confirmed=args.customer_confirmed,
            customer_confirmation_note=args.confirmation_note,
        )
    except (ConfigError, DecisionError) as error:
        print(error)
        return 1
    except OperationalError as error:
        print(f"Database error: {error.orig}")
        return 1
    print_outcome(outcome)
    return 0


if __name__ == "__main__":
    sys.exit(main())
