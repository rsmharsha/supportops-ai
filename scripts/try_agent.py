"""Run one investigation agent live on a ticket and print its structured output. Costs a few cents per run.

Every agent except triage first needs the triage result, so triage always runs first. The knowledge agent also
gets the log and configuration findings, as it will in the workflow.
"""

import argparse
import sys

from agents import AgentsException
from openai import OpenAIError
from sqlmodel import Session

from app.config import ConfigError
from app.database.engine import get_engine
from app.models.support import SupportTicket
from support_agents.common import InvestigationContext
from support_agents.configuration_agent import run_configuration_agent
from support_agents.database_agent import run_database_agent
from support_agents.deployment_agent import run_deployment_agent
from support_agents.knowledge_agent import run_knowledge_agent
from support_agents.log_agent import run_log_agent
from support_agents.triage_agent import run_triage

INVESTIGATION_AGENTS = {
    "log": run_log_agent,
    "database": run_database_agent,
    "configuration": run_configuration_agent,
    "deployment": run_deployment_agent,
    "knowledge": run_knowledge_agent,
}


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run one investigation agent on a support ticket.")
    parser.add_argument("agent", choices=["triage", *INVESTIGATION_AGENTS])
    parser.add_argument("--ticket", default="TKT-1001")
    return parser.parse_args()


def main() -> int:
    # Windows consoles default to a code page that cannot print the curly quotes the models often write.
    sys.stdout.reconfigure(encoding="utf-8")
    args = parse_args()
    try:
        engine = get_engine()
        with Session(engine) as session:
            ticket = session.get(SupportTicket, args.ticket)
        if ticket is None:
            print(f"Ticket {args.ticket} not found. Run the Scenario 01 simulation first.")
            return 1

        context = InvestigationContext(customer_id=ticket.customer_id, engine=engine)
        triage = run_triage(context, ticket)
        if args.agent == "triage":
            output = triage
        elif args.agent == "knowledge":
            # Like the workflow will: the Knowledge Agent gets what the log and configuration agents found.
            earlier_findings = [
                run_log_agent(context, ticket, triage).summary,
                run_configuration_agent(context, ticket, triage).summary,
            ]
            output = run_knowledge_agent(context, ticket, triage, earlier_findings)
        else:
            output = INVESTIGATION_AGENTS[args.agent](context, ticket, triage)
    except ConfigError as error:
        print(f"Config problem: {error}")
        return 1
    except AgentsException as error:
        print(f"Agent run failed: {type(error).__name__}: {error}")
        return 1
    except OpenAIError as error:
        print(f"OpenAI error: {error}")
        return 1

    print(output.model_dump_json(indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
