"""How each agent is put together. No LLM is called."""

from datetime import UTC, datetime
from typing import get_args

import pytest
from agents import Runner
from agents.agent_output import AgentOutputSchema
from sqlmodel import select

from app.models.support import Deployment, ServiceName, SupportTicket
from support_agents.common import (
    MAX_TURNS,
    InvestigationContext,
    format_local_and_utc,
    get_customer_timezone,
    run_agent,
)
from support_agents.communication_agent import CustomerReply, build_communication_agent
from support_agents.configuration_agent import (
    ConfigurationFindings,
    build_configuration_agent,
)
from support_agents.database_agent import DatabaseFindings, build_database_agent
from support_agents.deployment_agent import DeploymentFindings, build_deployment_agent
from support_agents.knowledge_agent import (
    KnowledgeFindings,
    build_knowledge_agent,
    build_knowledge_prompt,
)
from support_agents.log_agent import LogFindings, build_log_agent
from support_agents.rca_agent import RcaResult, build_rca_agent
from support_agents.remediation_agent import (
    RemediationProposal,
    build_remediation_agent,
)
from support_agents.triage_agent import (
    TriageResult,
    build_case_brief,
    build_triage_agent,
    build_triage_prompt,
)


def tool_names(agent) -> set[str]:
    return {tool.name for tool in agent.tools}


def test_triage_agent_uses_the_model_from_env(monkeypatch):
    monkeypatch.setenv("OPENAI_MODEL", "test-model")
    agent = build_triage_agent()
    assert agent.model == "test-model"
    assert agent.output_type is TriageResult
    assert tool_names(agent) == {"find_product", "find_warehouse", "get_customer_settings"}


def test_triage_output_is_a_valid_strict_schema():
    schema = AgentOutputSchema(TriageResult).json_schema()
    assert "customer_id" not in schema["properties"]


def test_triage_prompt_contains_the_ticket(incident):
    ticket = incident.session.get(SupportTicket, "TKT-1001")
    prompt = build_triage_prompt(ticket, "Asia/Kolkata")
    assert "TKT-1001" in prompt and "since this morning" in prompt and "Asia/Kolkata" in prompt and "UTC" in prompt


def test_ticket_time_shows_local_and_utc():
    opened_at = datetime(2026, 10, 13, 4, 30, tzinfo=UTC)
    assert format_local_and_utc(opened_at, "Asia/Kolkata") == "2026-10-13 10:00 Asia/Kolkata (04:30 UTC)"


def test_customer_timezone_comes_from_settings(incident):
    assert get_customer_timezone(incident.engine, 101) == "Asia/Kolkata"


def test_affected_service_names_match_the_deployments(incident):
    allowed = set(get_args(ServiceName))
    deployed = {row.service_name for row in incident.session.exec(select(Deployment)).all()}
    assert deployed <= allowed
    assert "unknown" in TriageResult.model_json_schema()["properties"]["affected_service"]["description"]


INVESTIGATION_AGENTS = [
    (build_log_agent, LogFindings, {"summarize_product_skips", "search_logs", "get_run_log"}),
    (build_database_agent, DatabaseFindings, {"get_replenishment_snapshot", "get_demand_history"}),
    (
        build_configuration_agent,
        ConfigurationFindings,
        {"get_supplier_mappings", "get_customer_settings", "get_configuration_changes"},
    ),
    (build_deployment_agent, DeploymentFindings, {"list_deployments", "search_logs"}),
    (build_knowledge_agent, KnowledgeFindings, {"search_knowledge"}),
]


@pytest.mark.parametrize(("build_agent", "output_type", "expected_tools"), INVESTIGATION_AGENTS)
def test_investigation_agents_are_wired(monkeypatch, build_agent, output_type, expected_tools):
    monkeypatch.setenv("OPENAI_MODEL", "test-model")
    agent = build_agent()
    assert agent.model == "test-model"
    assert agent.output_type is output_type
    assert tool_names(agent) == expected_tools
    AgentOutputSchema(output_type).json_schema()


def test_rca_agent_has_no_tools(monkeypatch):
    monkeypatch.setenv("OPENAI_MODEL", "test-model")
    agent = build_rca_agent()
    assert agent.tools == []
    assert agent.output_type is RcaResult
    AgentOutputSchema(RcaResult).json_schema()


def test_remediation_agent_can_only_propose_allowed_actions(monkeypatch):
    monkeypatch.setenv("OPENAI_MODEL", "test-model")
    agent = build_remediation_agent()
    assert tool_names(agent) == {"get_supplier_mappings"}
    schema = AgentOutputSchema(RemediationProposal).json_schema()
    assert schema["properties"]["action_type"]["enum"] == ["reactivate_supplier_mapping", "no_allowed_action"]
    alternative_schema = schema["$defs"]["AlternativeAction"]["properties"]["action_type"]
    assert alternative_schema["const"] == "map_alternative_supplier"


def test_communication_agent_has_no_tools(monkeypatch):
    monkeypatch.setenv("OPENAI_MODEL", "test-model")
    agent = build_communication_agent()
    assert agent.tools == []
    assert agent.output_type is CustomerReply
    AgentOutputSchema(CustomerReply).json_schema()


def test_configuration_agent_can_report_a_customer_made_change():
    assert "customer_made_change" in ConfigurationFindings.model_json_schema()["properties"]


def test_case_brief_gives_agents_the_triage_ids(incident):
    ticket = incident.session.get(SupportTicket, "TKT-1001")
    triage = TriageResult(
        summary="BRK-102 missing at Bengaluru DC.",
        category="replenishment",
        severity="high",
        severity_reason="Low stock.",
        affected_service="ReplenishmentService",
        product_id=501,
        part_number="BRK-102",
        warehouse_id=1,
        warehouse_name="Bengaluru DC",
        problem_started_hint="since this morning",
        investigations=["logs", "database", "configuration"],
        check_deployments=True,
        check_deployments_reason="Started this morning.",
    )
    brief = build_case_brief(ticket, triage, "Asia/Kolkata")
    assert "product_id 501" in brief and "warehouse_id 1" in brief and "ReplenishmentService" in brief


def test_knowledge_prompt_includes_earlier_findings():
    prompt = build_knowledge_prompt("Case brief.", ["NO_ELIGIBLE_SUPPLIER for 501", "8001 deactivated by IMPORT"])
    assert prompt.startswith("Case brief.")
    assert "- NO_ELIGIBLE_SUPPLIER for 501" in prompt and "- 8001 deactivated by IMPORT" in prompt
    assert build_knowledge_prompt("Case brief.", None) == "Case brief."


def test_every_run_is_limited_to_max_turns(monkeypatch, incident):
    captured = {}

    class FakeResult:
        def final_output_as(self, cls, raise_if_incorrect_type):
            return "output"

    def fake_run_sync(agent, prompt, context, max_turns):
        captured["max_turns"] = max_turns
        return FakeResult()

    monkeypatch.setattr(Runner, "run_sync", fake_run_sync)
    monkeypatch.setenv("OPENAI_MODEL", "test-model")
    context = InvestigationContext(customer_id=101, engine=incident.engine)

    assert run_agent(build_triage_agent(), "prompt", context) == "output"
    assert captured["max_turns"] == MAX_TURNS == 10
