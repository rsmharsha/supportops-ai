import json
from typing import Literal

from agents import Agent
from pydantic import BaseModel, Field

from app.config import get_agent_model
from app.models.support import IncidentEvidence
from support_agents.common import InvestigationContext, run_agent

RCA_INSTRUCTIONS = """
You are the RCA Agent of SupportOps AI at Syncora Systems. You receive a support case and every piece of evidence
the investigation collected. You work out the root cause by correlating that evidence. You have no tools and must
not ask for more data: reason only from the evidence given.

How to reason:
1. Build a timeline in UTC from the evidence: the last time the feature worked, every change (configuration
   changes, deployments), and the first time it failed.
2. A cause must lie between the last success and the first failure. Something that happened before the last
   success cannot be the cause, because the feature still worked after it.
3. Check each candidate cause against all the evidence: data problems, configuration changes, deployments.
   Put every candidate you exclude in ruled_out with the evidence that excludes it. Every deployment the evidence
   mentions must appear either as the root cause or in ruled_out.
4. List every affected product and warehouse. The log_skip_summary evidence lists every warehouse where the
   product is currently skipped. Set reported_by_customer to true only for the warehouse named in the ticket.
   Always set added_by_check to false; the system uses it for locations it adds.
5. If a configuration change made by the customer caused the problem (change source IMPORT or USER), set
   caused_by_customer_change to true.

Rules:
- Every supporting_evidence item must cite the evidence_id of the evidence row it comes from.
- If evidence is missing because an investigation step failed, say so and lower your confidence.
- Confidence high means the timeline and several independent pieces of evidence agree.
- Past incidents of other customers may inform your reasoning, but never mention or guess which customer they
  belonged to.
""".strip()


class CausalStep(BaseModel):
    time_utc: str | None = Field(description="YYYY-MM-DD HH:MM:SS, or null if the evidence gives no time.")
    event: str


class SupportingEvidence(BaseModel):
    evidence_id: int = Field(description="The evidence_id of the evidence row this finding comes from.")
    source: str
    finding: str


class RuledOutCause(BaseModel):
    candidate: str
    reason: str


class AffectedLocation(BaseModel):
    product_id: int
    warehouse_id: int
    reported_by_customer: bool
    added_by_check: bool = Field(description="Always false in your answer. The system sets it for locations it adds.")


class RcaResult(BaseModel):
    root_cause: str
    root_cause_type: Literal["configuration_change", "deployment", "data_issue", "platform_bug", "unknown"]
    causal_chain: list[CausalStep]
    confidence: Literal["high", "medium", "low"]
    confidence_reason: str
    supporting_evidence: list[SupportingEvidence]
    ruled_out: list[RuledOutCause]
    affected_locations: list[AffectedLocation]
    caused_by_customer_change: bool
    open_questions: list[str]


def build_rca_agent() -> Agent[InvestigationContext]:
    return Agent[InvestigationContext](
        name="RCA Agent",
        instructions=RCA_INSTRUCTIONS,
        tools=[],
        output_type=RcaResult,
        model=get_agent_model(),
    )


def format_evidence(evidence_rows: list[IncidentEvidence]) -> str:
    blocks = []
    for row in evidence_rows:
        block = f"[evidence_id {row.evidence_id}] source={row.source}\nSummary: {row.summary}"
        if row.details:
            block += f"\nDetails: {json.dumps(row.details, default=str)}"
        blocks.append(block)
    return "\n\n".join(blocks)


def build_rca_prompt(case_brief: str, evidence_rows: list[IncidentEvidence], missing_steps: list[str]) -> str:
    prompt = f"{case_brief}\n\nEvidence collected:\n\n{format_evidence(evidence_rows)}"
    if missing_steps:
        prompt += f"\n\nThese investigation steps failed, so their evidence is missing: {', '.join(missing_steps)}"
    return prompt


def run_rca_agent(
    context: InvestigationContext, case_brief: str, evidence_rows: list[IncidentEvidence], missing_steps: list[str]
) -> RcaResult:
    return run_agent(build_rca_agent(), build_rca_prompt(case_brief, evidence_rows, missing_steps), context)
