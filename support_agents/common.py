from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from agents import Agent, AgentsException, Runner
from openai import OpenAIError
from pydantic import BaseModel
from sqlalchemy import Engine
from sqlmodel import Session

from app.logging_setup import LOG_FILE
from app.models.configuration import CustomerSettings

# Enough for a careful investigation, low enough that a confused agent cannot loop through tool calls.
MAX_TURNS = 10
# Errors an agent run can end with. Anything else is a bug in our own code and should not be hidden.
AGENT_ERRORS = (AgentsException, OpenAIError)


@dataclass
class InvestigationContext:
    """Set by the caller, never by the model. Tools read the customer from here, so the model cannot pick a tenant."""

    customer_id: int
    engine: Engine
    log_file: Path = LOG_FILE
    # The incident being investigated, so knowledge search never returns the incident to itself.
    incident_uid: str | None = None


def get_customer_timezone(engine: Engine, customer_id: int) -> str:
    with Session(engine) as session:
        settings = session.get(CustomerSettings, customer_id)
    return settings.timezone if settings else "UTC"


def format_local_and_utc(moment: datetime, timezone_name: str) -> str:
    """'2026-10-13 10:00 Asia/Kolkata (04:30 UTC)'. A ticket's "this morning" is the customer's morning, not UTC's."""
    local_moment = moment.astimezone(ZoneInfo(timezone_name))
    return f"{local_moment:%Y-%m-%d %H:%M} {timezone_name} ({moment.astimezone(UTC):%H:%M} UTC)"


def run_agent(agent: Agent[InvestigationContext], prompt: str, context: InvestigationContext) -> BaseModel:
    """Run one agent to completion and return its structured output."""
    result = Runner.run_sync(agent, prompt, context=context, max_turns=MAX_TURNS)
    return result.final_output_as(agent.output_type, raise_if_incorrect_type=True)
