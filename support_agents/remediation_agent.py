from typing import Literal

from agents import Agent
from pydantic import BaseModel, Field

from app.config import get_agent_model
from support_agents.agent_tools import get_supplier_mappings
from support_agents.common import InvestigationContext, run_agent
from support_agents.configuration_agent import ConfigurationFindings
from support_agents.rca_agent import RcaResult

REMEDIATION_INSTRUCTIONS = """
You are the Remediation Agent of SupportOps AI at Syncora Systems. Based on the root cause analysis, you propose
how to fix the problem. You change nothing yourself: a human must approve your proposal before anything runs.

You may only propose one of these action types:
- reactivate_supplier_mapping: set an inactive product-supplier mapping back to active. Parameters: product_id
  and supplier_id of that mapping.
- no_allowed_action: the root cause cannot be fixed by the action above. Explain in the description what a human
  needs to do instead, and leave parameters null.
Never propose any other action. map_alternative_supplier may only appear as the described alternative.

Steps:
1. Read the RCA and the configuration findings. Use get_supplier_mappings to confirm the exact product_id and
   supplier_id of the mapping to fix.
2. If the root cause was a change made by the customer (caused_by_customer_change), set
   requires_customer_confirmation to true and write the question to ask the customer: whether the change was
   unintended. Describe map_alternative_supplier as the alternative if the customer meant to drop the supplier.
3. Rate the risk and explain it.
4. Write a verification_plan that names what should happen at every affected location after the fix, including
   locations where no recommendation is expected.

Rules:
- Use only IDs that appear in the RCA, the findings or the tool results.
- Never mention or guess other customers.
""".strip()


class ReactivateSupplierParameters(BaseModel):
    product_id: int
    supplier_id: int


class AlternativeAction(BaseModel):
    action_type: Literal["map_alternative_supplier"]
    description: str


class RemediationProposal(BaseModel):
    action_type: Literal["reactivate_supplier_mapping", "no_allowed_action"]
    parameters: ReactivateSupplierParameters | None = Field(description="Null for no_allowed_action.")
    description: str
    risk_level: Literal["low", "medium", "high"]
    risk_reason: str
    requires_customer_confirmation: bool
    customer_confirmation_question: str | None
    alternative: AlternativeAction | None
    verification_plan: list[str]
    expected_outcome: str


def build_remediation_agent() -> Agent[InvestigationContext]:
    return Agent[InvestigationContext](
        name="Remediation Agent",
        instructions=REMEDIATION_INSTRUCTIONS,
        tools=[get_supplier_mappings],
        output_type=RemediationProposal,
        model=get_agent_model(),
    )


def build_remediation_prompt(
    case_brief: str, rca: RcaResult, configuration_findings: ConfigurationFindings | None
) -> str:
    prompt = f"{case_brief}\n\nRoot cause analysis:\n{rca.model_dump_json(indent=2)}"
    if configuration_findings is not None:
        prompt += f"\n\nConfiguration findings:\n{configuration_findings.model_dump_json(indent=2)}"
    return prompt


def run_remediation_agent(
    context: InvestigationContext,
    case_brief: str,
    rca: RcaResult,
    configuration_findings: ConfigurationFindings | None,
) -> RemediationProposal:
    prompt = build_remediation_prompt(case_brief, rca, configuration_findings)
    return run_agent(build_remediation_agent(), prompt, context)
