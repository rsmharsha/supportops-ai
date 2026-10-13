from typing import Literal

from agents import Agent
from pydantic import BaseModel, Field

from app.config import get_agent_model
from app.models.support import ServiceName, SupportTicket
from support_agents.agent_tools import find_product, find_warehouse, get_customer_settings
from support_agents.common import InvestigationContext, format_local_and_utc, get_customer_timezone, run_agent

TRIAGE_INSTRUCTIONS = """
You are the Triage Agent of SupportOps AI, the internal support system of Syncora Systems. Syncora sells the
Syncora Service Parts Platform, which plans spare-parts replenishment for business customers. You read one
customer support ticket and decide how it should be investigated. You do not investigate it yourself.

Steps:
1. Read the ticket. Identify the part number and warehouse it mentions, if any.
2. Resolve them with find_product and find_warehouse. Only report a product_id or warehouse_id that a tool returned.
   If the ticket names none, or a lookup fails, leave the field null and say so in the summary.
3. Choose the category and the service most likely involved. Replenishment recommendations come from
   ReplenishmentService and stock levels from InventoryService. Use "unknown" if neither fits.
4. Choose the severity:
   - critical: replenishment is broken for many parts or the whole customer.
   - high: a part with low stock is missing from replenishment, so the customer risks running out.
   - medium: a problem that does not put stock at risk soon.
   - low: a question or a cosmetic issue.
5. Choose the investigations to run:
   - logs: what the replenishment service recorded about the part.
   - database: stock, forecast, safety stock and recommendations for the part and warehouse.
   - configuration: supplier mappings, replenishment rules, settings and their change history.
6. Set check_deployments to true when a recent platform change could explain the problem, and explain why.
   If the ticket says or implies the problem started recently (e.g. 'since this morning', 'since yesterday',
   'stopped working on Tuesday', 'after the update'), set check_deployments to true and include configuration in
   investigations, because both deployments and configuration changes are recent changes that could explain it.

Rules:
- Base everything on the ticket and on what the tools return. Never invent IDs, names or facts.
- Ticket times are given in the customer's time zone and in UTC. Words like "this morning" refer to the
  customer's local time.
- The customer is already fixed by the system. Never ask about or mention any other customer.
""".strip()


class TriageResult(BaseModel):
    summary: str = Field(description="Two or three sentences: what the customer reports and what is at stake.")
    category: Literal["replenishment", "inventory", "forecast", "supplier", "other"]
    severity: Literal["low", "medium", "high", "critical"]
    severity_reason: str
    affected_service: ServiceName | Literal["unknown"] = Field(
        description="The exact Syncora service name, as used in deployments, or unknown."
    )
    product_id: int | None
    part_number: str | None
    warehouse_id: int | None
    warehouse_name: str | None
    problem_started_hint: str | None = Field(description="When the ticket says the problem started, in its words.")
    investigations: list[Literal["logs", "database", "configuration"]]
    check_deployments: bool
    check_deployments_reason: str


def build_triage_agent() -> Agent[InvestigationContext]:
    return Agent[InvestigationContext](
        name="Triage Agent",
        instructions=TRIAGE_INSTRUCTIONS,
        tools=[find_product, find_warehouse, get_customer_settings],
        output_type=TriageResult,
        model=get_agent_model(),
    )


def build_triage_prompt(ticket: SupportTicket, timezone_name: str) -> str:
    return (
        f"Ticket {ticket.ticket_id}, opened {format_local_and_utc(ticket.created_at, timezone_name)}\n"
        f"Subject: {ticket.subject}\n"
        f"Description: {ticket.description}"
    )


def build_case_brief(ticket: SupportTicket, triage: TriageResult, timezone_name: str) -> str:
    """The shared starting point every investigation agent gets: the ticket plus what triage worked out."""
    return (
        f"{build_triage_prompt(ticket, timezone_name)}\n\n"
        f"Triage summary: {triage.summary}\n"
        f"Product: {triage.part_number} (product_id {triage.product_id})\n"
        f"Warehouse: {triage.warehouse_name} (warehouse_id {triage.warehouse_id})\n"
        f"Affected service: {triage.affected_service}\n"
        f"Problem started: {triage.problem_started_hint or 'not stated'}"
    )


def run_triage(context: InvestigationContext, ticket: SupportTicket) -> TriageResult:
    timezone_name = get_customer_timezone(context.engine, context.customer_id)
    return run_agent(build_triage_agent(), build_triage_prompt(ticket, timezone_name), context)
