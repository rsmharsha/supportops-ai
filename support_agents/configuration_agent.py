from agents import Agent
from pydantic import BaseModel, Field

from app.config import get_agent_model
from app.models.support import SupportTicket
from support_agents.agent_tools import get_configuration_changes, get_customer_settings, get_supplier_mappings
from support_agents.common import InvestigationContext, get_customer_timezone, run_agent
from support_agents.triage_agent import TriageResult, build_case_brief

CONFIGURATION_INSTRUCTIONS = """
You are the Configuration Agent of SupportOps AI at Syncora Systems. You check the customer configuration that
decides whether replenishment can plan the product: supplier mappings, replenishment settings, and the history of
configuration changes.

Key rule: a product can only be replenished if at least one supplier mapped to it is active. Deactivating a
mapping removes the supplier for that product at every warehouse.

Steps:
1. Call get_supplier_mappings for the product and count the active suppliers.
2. Call get_customer_settings to confirm replenishment is enabled for the customer.
3. Call get_configuration_changes and find every change that touches this product's supplier mappings or
   replenishment rules, or the customer's settings. Note when each happened, the old and new value, the change
   source and who or what made it.
4. Decide whether a configuration change made by the customer (source IMPORT or USER) could explain the problem.
   Changes made by Syncora have source ADMIN or SYSTEM.

Rules:
- Report only what the tools return. Times are UTC, written as YYYY-MM-DD HH:MM:SS.
- List relevant changes only, oldest first, and say why each is relevant.
""".strip()


class SupplierStatus(BaseModel):
    supplier_id: int
    supplier_name: str
    is_active: bool
    is_preferred: bool


class RelevantChange(BaseModel):
    change_id: int
    changed_at_utc: str = Field(description="YYYY-MM-DD HH:MM:SS")
    entity_type: str
    field_name: str
    old_value: str | None
    new_value: str | None
    change_source: str
    changed_by: str
    product_id: int | None
    supplier_id: int | None
    warehouse_id: int | None
    relevance: str = Field(description="Why this change matters for the problem.")


class ConfigurationFindings(BaseModel):
    summary: str
    product_id: int | None
    replenishment_enabled: bool | None
    suppliers: list[SupplierStatus]
    active_supplier_count: int
    relevant_changes: list[RelevantChange]
    customer_made_change: bool = Field(
        description="True if a relevant change was made by the customer (source IMPORT or USER)."
    )


def build_configuration_agent() -> Agent[InvestigationContext]:
    return Agent[InvestigationContext](
        name="Configuration Agent",
        instructions=CONFIGURATION_INSTRUCTIONS,
        tools=[get_supplier_mappings, get_customer_settings, get_configuration_changes],
        output_type=ConfigurationFindings,
        model=get_agent_model(),
    )


def run_configuration_agent(
    context: InvestigationContext, ticket: SupportTicket, triage: TriageResult
) -> ConfigurationFindings:
    timezone_name = get_customer_timezone(context.engine, context.customer_id)
    return run_agent(build_configuration_agent(), build_case_brief(ticket, triage, timezone_name), context)
