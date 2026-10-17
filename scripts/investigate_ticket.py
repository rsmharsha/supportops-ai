"""Run the full investigation for one ticket and print the root cause analysis. Costs roughly 10 to 20 cents."""

import argparse
import sys

from app.config import ConfigError
from app.database.engine import get_engine
from workflow.incident_workflow import IncidentState, InvestigationError, investigate_ticket


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Investigate a support ticket with the SupportOps AI agents.")
    parser.add_argument("--ticket", default="TKT-1001")
    return parser.parse_args()


def print_result(state: IncidentState) -> None:
    rca = state.rca
    print(f"\n{state.incident.incident_number} for {state.ticket.ticket_id}")
    print(f"Type: {rca.root_cause_type}, confidence {rca.confidence}")
    print(f"Root cause: {rca.root_cause}")
    print("Causal chain:")
    for step in rca.causal_chain:
        print(f"  {step.time_utc or '?':19}  {step.event}")
    print("Ruled out:")
    for cause in rca.ruled_out:
        print(f"  - {cause.candidate}: {cause.reason}")
    print("Affected locations:")
    for location in rca.affected_locations:
        flags = ["reported by customer" if location.reported_by_customer else "not reported"]
        if location.added_by_check:
            flags.append("added by check")
        print(f"  - product {location.product_id} at warehouse {location.warehouse_id} ({', '.join(flags)})")
    print(f"Caused by customer change: {rca.caused_by_customer_change}")
    print(f"Evidence cited: {sorted({item.evidence_id for item in rca.supporting_evidence})}")
    if state.failed_steps:
        print(f"Failed steps: {', '.join(state.failed_steps)}")

    proposal = state.remediation
    print(f"\nProposed fix: {proposal.action_type}, risk {proposal.risk_level}")
    print(f"  {proposal.description}")
    if proposal.parameters is not None:
        print(f"  Parameters: product {proposal.parameters.product_id}, supplier {proposal.parameters.supplier_id}")
    if proposal.requires_customer_confirmation:
        print(f"  Needs customer confirmation: {proposal.customer_confirmation_question}")
    if proposal.alternative is not None:
        print(f"  Alternative ({proposal.alternative.action_type}): {proposal.alternative.description}")
    print("  Verification plan:")
    for step in proposal.verification_plan:
        print(f"    - {step}")
    print(f"\nIncident status: {state.incident.status}")


def main() -> int:
    # Windows consoles default to a code page that cannot print the curly quotes the models often write.
    sys.stdout.reconfigure(encoding="utf-8")
    args = parse_args()
    try:
        state = investigate_ticket(get_engine(), args.ticket, report_progress=lambda step: print(f"... {step}"))
    except (ConfigError, InvestigationError) as error:
        print(error)
        return 1
    print_result(state)
    return 0


if __name__ == "__main__":
    sys.exit(main())
