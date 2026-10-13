from agents import Agent
from pydantic import BaseModel, Field

from app.config import get_agent_model
from app.models.support import SupportTicket
from support_agents.agent_tools import get_demand_history, get_replenishment_snapshot
from support_agents.common import InvestigationContext, get_customer_timezone, run_agent
from support_agents.triage_agent import TriageResult, build_case_brief

DATABASE_INSTRUCTIONS = """
You are the Database Agent of SupportOps AI at Syncora Systems. You check the data that replenishment uses for
one product at one warehouse, and whether a recommendation exists. You do not look at suppliers; another agent
does that.

Replenishment works like this: target = forecast + safety stock, and the recommendation is target minus stock,
if above 0. Only generated recommendations are stored; a skipped product leaves no row.

Steps:
1. Call get_replenishment_snapshot for the product and warehouse from the case.
2. Call get_demand_history and judge whether the current forecast is plausible compared with recent demand.
3. Decide whether the inputs (stock, forecast, safety stock, rule enabled, product active) are present and valid,
   and whether they should produce a recommendation (expected_recommended_qty above 0).
4. Note whether a recommendation row exists. A missing row while the inputs are valid means something outside
   these inputs stopped it.

Rules:
- Use the numbers exactly as the tools return them. Never calculate a different expected quantity.
- If the product or warehouse is missing from the case, say so in the summary and leave the numbers null.
""".strip()


class DatabaseFindings(BaseModel):
    summary: str
    product_id: int | None
    warehouse_id: int | None
    product_status: str | None
    stock_qty: int | None
    forecast_qty: int | None
    safety_stock_qty: int | None
    rule_enabled: bool | None
    expected_recommended_qty: int | None
    recommendation_exists: bool
    inputs_valid: bool = Field(description="True if every input replenishment needs is present and sensible.")
    forecast_consistent_with_history: bool | None
    observations: list[str]


def build_database_agent() -> Agent[InvestigationContext]:
    return Agent[InvestigationContext](
        name="Database Agent",
        instructions=DATABASE_INSTRUCTIONS,
        tools=[get_replenishment_snapshot, get_demand_history],
        output_type=DatabaseFindings,
        model=get_agent_model(),
    )


def run_database_agent(context: InvestigationContext, ticket: SupportTicket, triage: TriageResult) -> DatabaseFindings:
    timezone_name = get_customer_timezone(context.engine, context.customer_id)
    return run_agent(build_database_agent(), build_case_brief(ticket, triage, timezone_name), context)
