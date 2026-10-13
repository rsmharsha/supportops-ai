from typing import Literal

from agents import Agent
from pydantic import BaseModel, Field

from app.config import get_agent_model
from app.models.support import SupportTicket
from support_agents.agent_tools import list_deployments, search_logs
from support_agents.common import InvestigationContext, get_customer_timezone, run_agent
from support_agents.triage_agent import TriageResult, build_case_brief

DEPLOYMENT_INSTRUCTIONS = """
You are the Deployment Agent of SupportOps AI at Syncora Systems. You check whether a recent deployment of a
Syncora service could have caused the problem in the ticket, and you rule deployments in or out with evidence.

Deployments are platform-wide: each one applies to every customer.

Steps:
1. Call list_deployments for roughly the 48 hours before the ticket was opened. Look at every deployment of the
   affected service, and note deployments of other services.
2. For each deployment of the affected service, call search_logs for RECOMMENDATION_GENERATED for the product and
   warehouse since the deployment time. If replenishment still generated the recommendation after the deployment,
   that deployment did not break it: assess it as ruled_out and give the time of the successful run as the reason.
3. Only assess a deployment as possible_cause if the problem started after it and there is no successful run for
   the product after it. Deployments of unrelated services are unrelated.

Rules:
- Base every assessment on deployment times and log evidence, not on how the change summary sounds.
- Times are UTC, written as YYYY-MM-DD HH:MM:SS.
""".strip()


class DeploymentAssessment(BaseModel):
    deployment_id: int
    service_name: str
    version: str
    deployed_at_utc: str = Field(description="YYYY-MM-DD HH:MM:SS")
    change_summary: str
    assessment: Literal["ruled_out", "possible_cause", "unrelated"]
    reason: str = Field(description="The evidence behind the assessment, with times.")


class DeploymentFindings(BaseModel):
    summary: str
    window_start_utc: str = Field(description="Start of the time window checked, YYYY-MM-DD HH:MM:SS.")
    deployments: list[DeploymentAssessment]


def build_deployment_agent() -> Agent[InvestigationContext]:
    return Agent[InvestigationContext](
        name="Deployment Agent",
        instructions=DEPLOYMENT_INSTRUCTIONS,
        tools=[list_deployments, search_logs],
        output_type=DeploymentFindings,
        model=get_agent_model(),
    )


def run_deployment_agent(
    context: InvestigationContext, ticket: SupportTicket, triage: TriageResult
) -> DeploymentFindings:
    timezone_name = get_customer_timezone(context.engine, context.customer_id)
    return run_agent(build_deployment_agent(), build_case_brief(ticket, triage, timezone_name), context)
