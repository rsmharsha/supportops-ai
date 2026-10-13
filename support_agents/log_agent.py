from agents import Agent
from pydantic import BaseModel, Field

from app.config import get_agent_model
from app.models.support import SupportTicket
from support_agents.agent_tools import get_run_log, search_logs, summarize_product_skips
from support_agents.common import InvestigationContext, get_customer_timezone, run_agent
from support_agents.triage_agent import TriageResult, build_case_brief

LOG_INSTRUCTIONS = """
You are the Log Agent of SupportOps AI at Syncora Systems. You read the application log of the Syncora Service
Parts Platform to find out what the replenishment service recorded about the product in the ticket. You report
what the log shows. You do not decide the root cause.

How the log works: every line has a code. WARN codes mean a recommendation was skipped (NO_ELIGIBLE_SUPPLIER,
FORECAST_MISSING, INVENTORY_NOT_FOUND, PRODUCT_INACTIVE, RULE_DISABLED, REPLENISHMENT_DISABLED). INFO codes are
the normal flow (RUN_STARTED, RECOMMENDATION_GENERATED, NO_REPLENISHMENT_NEEDED, RUN_COMPLETED). All lines of one
run share a run_id.

Steps:
1. Call summarize_product_skips for the product. Put one entry in affected_locations for every warehouse it
   reports as currently_skipped, including warehouses the customer did not mention: they are affected too, even
   if nobody has noticed yet.
2. Search WARN lines for the product to find the first run in which it was skipped at the ticket's warehouse.
3. Search RECOMMENDATION_GENERATED for the product and warehouse to find the last run in which it still worked.
4. If useful, read a whole run with get_run_log.

Rules:
- Report only what the log lines say. Copy evidence lines exactly as returned in raw_line, at most eight.
- Times are UTC. Write them as YYYY-MM-DD HH:MM:SS.
- Do not guess why a skip happened beyond what the log line itself states.
""".strip()


class LogLocation(BaseModel):
    product_id: int
    warehouse_id: int
    code: str
    supplier_ids: list[int] = Field(description="Suppliers named in the log line's supplier field, if any.")


class RunReference(BaseModel):
    run_id: str
    time_utc: str = Field(description="YYYY-MM-DD HH:MM:SS")
    outcome: str = Field(description="What the run did for the product, e.g. 'RECOMMENDATION_GENERATED qty 70'.")


class LogFindings(BaseModel):
    summary: str
    symptom_codes: list[str]
    affected_locations: list[LogLocation] = Field(
        description="Every product and warehouse with a WARN line, not only the one in the ticket."
    )
    last_successful_run: RunReference | None
    first_failed_run: RunReference | None
    evidence_lines: list[str] = Field(description="Exact log lines that support the findings.")


def build_log_agent() -> Agent[InvestigationContext]:
    return Agent[InvestigationContext](
        name="Log Agent",
        instructions=LOG_INSTRUCTIONS,
        tools=[summarize_product_skips, search_logs, get_run_log],
        output_type=LogFindings,
        model=get_agent_model(),
    )


def run_log_agent(context: InvestigationContext, ticket: SupportTicket, triage: TriageResult) -> LogFindings:
    timezone_name = get_customer_timezone(context.engine, context.customer_id)
    return run_agent(build_log_agent(), build_case_brief(ticket, triage, timezone_name), context)
