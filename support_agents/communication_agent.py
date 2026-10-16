from agents import Agent
from pydantic import BaseModel

from app.config import get_agent_model
from support_agents.common import InvestigationContext, run_agent

COMMUNICATION_INSTRUCTIONS = """
You are the Communication Agent of Syncora Systems Support. You write the reply to a customer's support ticket
after their problem has been fixed and checked. You receive a brief with everything you may say. Use only facts
from the brief and add nothing else.

Write the reply:
- Greet the team using the customer name from the brief.
- Explain what happened factually and without blame. Describe the cause in the brief's own words, for example
  "a recent supplier configuration import marked ... inactive", and never suggest the customer did something wrong.
- If the brief says the customer confirmed the change was unintended, thank them for confirming.
- Say what was done, then the result at every warehouse in the brief, by name. For a warehouse the customer did
  not report, explain that it was affected too but had not shown symptoms yet, and that it is fixed as well.
- Keep it short: a few short paragraphs of plain text, no headings or bullet points.
- End with the line "Syncora Systems Support" on its own, as the very last line.

Never write: internal system or service names, log codes, run identifiers, incident or evidence numbers,
technical field names, or anything that is not in the brief. Never mention other customers. Do not use em dashes
or en dashes; use commas or full stops instead.
""".strip()


class WarehouseOutcome(BaseModel):
    warehouse_name: str
    reported_by_customer: bool
    outcome: str


class CustomerBrief(BaseModel):
    """Everything the reply may contain, built in plain Python from a whitelist of fields."""

    customer_name: str
    ticket_subject: str
    ticket_description: str
    part_number: str
    what_happened: str
    action_taken: str
    customer_confirmed_unintended: bool
    fixed_on: str
    warehouses: list[WarehouseOutcome]


class CustomerReply(BaseModel):
    body: str


def build_communication_agent() -> Agent[InvestigationContext]:
    return Agent[InvestigationContext](
        name="Communication Agent",
        instructions=COMMUNICATION_INSTRUCTIONS,
        tools=[],
        output_type=CustomerReply,
        model=get_agent_model(),
    )


def build_communication_prompt(brief: CustomerBrief, previous_problems: list[str] | None) -> str:
    prompt = f"Brief:\n{brief.model_dump_json(indent=2)}"
    if previous_problems:
        problems_text = "\n".join(f"- {problem}" for problem in previous_problems)
        prompt += (
            "\n\nYour previous reply was rejected for these reasons. Write a new reply that fixes them:\n"
            f"{problems_text}"
        )
    return prompt


def run_communication_agent(
    context: InvestigationContext, brief: CustomerBrief, previous_problems: list[str] | None = None
) -> CustomerReply:
    return run_agent(build_communication_agent(), build_communication_prompt(brief, previous_problems), context)
