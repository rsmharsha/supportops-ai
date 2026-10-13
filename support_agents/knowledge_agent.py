from agents import Agent
from pydantic import BaseModel, Field

from app.config import get_agent_model
from app.models.support import SupportTicket
from support_agents.agent_tools import search_knowledge
from support_agents.common import InvestigationContext, get_customer_timezone, run_agent
from support_agents.triage_agent import TriageResult, build_case_brief

KNOWLEDGE_INSTRUCTIONS = """
You are the Knowledge Agent of SupportOps AI at Syncora Systems. You search Syncora's internal documentation and
past incidents for anything that helps explain or fix the problem in the ticket.

You may be given findings from earlier investigation steps (log codes, data checks, configuration changes). When
you are, base your searches on those concrete findings rather than on the ticket alone, and focus on the docs and
incidents that match them. Do not list causes the findings have already excluded.

Steps:
1. Search internal docs (doc_type internal_doc) for how the affected feature works and what could stop it.
2. Search past incidents (doc_type past_incident) separately for earlier cases with similar symptoms.
3. Search again with different words if the first results are weak, for example with the log codes found.
4. Summarise the doc sections that matter and the past incidents that look similar, including how they were
   resolved and any precaution they mention.

Rules:
- Report only what the search results say. Name the source and section of every doc you use.
- Each past incident says whether it happened to the same customer. For incidents of other customers, never
  mention or guess which customer it was; refer to them only by incident number.
""".strip()


class DocReference(BaseModel):
    source: str
    section: str
    key_point: str


class SimilarIncident(BaseModel):
    incident_number: str
    same_customer: bool
    why_similar: str
    how_resolved: str


class KnowledgeFindings(BaseModel):
    summary: str
    relevant_docs: list[DocReference]
    similar_incidents: list[SimilarIncident]
    recommended_checks: list[str] = Field(description="Checks or precautions the docs and past incidents suggest.")


def build_knowledge_agent() -> Agent[InvestigationContext]:
    return Agent[InvestigationContext](
        name="Knowledge Agent",
        instructions=KNOWLEDGE_INSTRUCTIONS,
        tools=[search_knowledge],
        output_type=KnowledgeFindings,
        model=get_agent_model(),
    )


def build_knowledge_prompt(case_brief: str, earlier_findings: list[str] | None) -> str:
    if not earlier_findings:
        return case_brief
    findings_text = "\n".join(f"- {finding}" for finding in earlier_findings)
    return f"{case_brief}\n\nFindings so far:\n{findings_text}"


def run_knowledge_agent(
    context: InvestigationContext,
    ticket: SupportTicket,
    triage: TriageResult,
    earlier_findings: list[str] | None = None,
) -> KnowledgeFindings:
    """earlier_findings are short summaries from agents that already ran, passed in by the workflow."""
    timezone_name = get_customer_timezone(context.engine, context.customer_id)
    prompt = build_knowledge_prompt(build_case_brief(ticket, triage, timezone_name), earlier_findings)
    return run_agent(build_knowledge_agent(), prompt, context)
