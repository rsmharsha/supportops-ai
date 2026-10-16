"""The orchestrator with every agent replaced by a fake, so these tests make no LLM calls."""

import pytest
from agents import MaxTurnsExceeded
from sqlmodel import Session, select

from app.models.support import Incident, IncidentEvidence, IncidentStatus, SupportTicket, TicketStatus
from support_agents import (
    configuration_agent,
    database_agent,
    deployment_agent,
    knowledge_agent,
    log_agent,
    rca_agent,
    triage_agent,
)
from support_agents.configuration_agent import ConfigurationFindings
from support_agents.database_agent import DatabaseFindings
from support_agents.deployment_agent import DeploymentFindings
from support_agents.knowledge_agent import KnowledgeFindings
from support_agents.log_agent import LogFindings, RunReference
from support_agents.rca_agent import AffectedLocation, RcaResult, SupportingEvidence
from support_agents.triage_agent import TriageResult
from workflow.incident_workflow import (
    ActiveIncidentError,
    InvestigationFailedError,
    TicketNotFoundError,
    investigate_ticket,
)


def make_triage(**changes) -> TriageResult:
    values = {
        "summary": "BRK-102 missing at Bengaluru DC.",
        "category": "replenishment",
        "severity": "high",
        "severity_reason": "Low stock.",
        "affected_service": "ReplenishmentService",
        "product_id": 501,
        "part_number": "BRK-102",
        "warehouse_id": 1,
        "warehouse_name": "Bengaluru DC",
        "problem_started_hint": "since this morning",
        "investigations": ["logs", "database", "configuration"],
        "check_deployments": True,
        "check_deployments_reason": "Started this morning.",
    }
    return TriageResult(**(values | changes))


def make_log_findings(last_successful_run=True) -> LogFindings:
    good_run = RunReference(run_id="good1", time_utc="2026-10-13 05:23:22", outcome="RECOMMENDATION_GENERATED qty 70")
    return LogFindings(
        summary="NO_ELIGIBLE_SUPPLIER for 501 after a good run.",
        symptom_codes=["NO_ELIGIBLE_SUPPLIER"],
        affected_locations=[],
        last_successful_run=good_run if last_successful_run else None,
        first_failed_run=None,
        evidence_lines=["line one", "line two"],
    )


def make_rca(locations: list[tuple[int, int, bool]]) -> RcaResult:
    return RcaResult(
        root_cause="Config import deactivated supplier 8001.",
        root_cause_type="configuration_change",
        causal_chain=[],
        confidence="high",
        confidence_reason="Timeline and evidence agree.",
        supporting_evidence=[],
        ruled_out=[],
        affected_locations=[
            AffectedLocation(
                product_id=product, warehouse_id=warehouse, reported_by_customer=reported, added_by_check=False
            )
            for product, warehouse, reported in locations
        ],
        caused_by_customer_change=True,
        open_questions=[],
    )


def default_outputs() -> dict:
    """What each fake agent returns unless a test replaces it. An Exception value makes that agent fail."""
    return {
        "triage": make_triage(),
        "log": make_log_findings(),
        "database": DatabaseFindings(
            summary="Inputs valid, no row.",
            product_id=501,
            warehouse_id=1,
            product_status="ACTIVE",
            stock_qty=20,
            forecast_qty=80,
            safety_stock_qty=10,
            rule_enabled=True,
            expected_recommended_qty=70,
            recommendation_exists=False,
            inputs_valid=True,
            forecast_consistent_with_history=True,
            observations=[],
        ),
        "configuration": ConfigurationFindings(
            summary="8001 deactivated by IMPORT.",
            product_id=501,
            replenishment_enabled=True,
            suppliers=[],
            active_supplier_count=0,
            relevant_changes=[],
            customer_made_change=True,
        ),
        "deployment": DeploymentFindings(
            summary="v2.4.0 ruled out.", window_start_utc="2026-10-11 05:23:00", deployments=[]
        ),
        "knowledge": KnowledgeFindings(
            summary="See INC-0907.", relevant_docs=[], similar_incidents=[], recommended_checks=[]
        ),
        "rca": make_rca([(501, 1, True), (501, 2, False)]),
    }


FAKED_AGENTS = [
    (triage_agent, "run_triage", "triage"),
    (log_agent, "run_log_agent", "log"),
    (database_agent, "run_database_agent", "database"),
    (configuration_agent, "run_configuration_agent", "configuration"),
    (deployment_agent, "run_deployment_agent", "deployment"),
    (knowledge_agent, "run_knowledge_agent", "knowledge"),
    (rca_agent, "run_rca_agent", "rca"),
]


@pytest.fixture
def fake_agents(monkeypatch):
    """Replace every agent with a fake that records its arguments. Tests change `outputs` before running."""
    calls = {}
    outputs = default_outputs()

    def make_fake(name):
        def fake(*args):
            calls[name] = args
            if isinstance(outputs[name], Exception):
                raise outputs[name]
            return outputs[name]

        return fake

    for module, function_name, name in FAKED_AGENTS:
        monkeypatch.setattr(module, function_name, make_fake(name))
    return {"calls": calls, "outputs": outputs}


def evidence_sources(engine, incident_number: str) -> list[str]:
    with Session(engine) as session:
        incident = session.exec(select(Incident).where(Incident.incident_number == incident_number)).one()
        rows = session.exec(
            select(IncidentEvidence)
            .where(IncidentEvidence.incident_id == incident.incident_id)
            .order_by(IncidentEvidence.evidence_id)
        ).all()
        return [row.source for row in rows]


def investigate(incident):
    return investigate_ticket(incident.engine, "TKT-1001", log_file=incident.log_file)


def test_full_investigation_records_every_step(incident, fake_agents):
    state = investigate(incident)

    assert state.incident.incident_number == "INC-1001"
    assert evidence_sources(incident.engine, "INC-1001") == [
        "triage_agent",
        "log_agent",
        "log_skip_summary",
        "database_agent",
        "configuration_agent",
        "deployment_agent",
        "knowledge_agent",
        "rca_agent",
    ]
    with Session(incident.engine) as session:
        saved = session.get(Incident, state.incident.incident_id)
        assert (saved.status, saved.category, saved.severity) == (IncidentStatus.INVESTIGATING, "replenishment", "high")
        assert saved.affected_service == "ReplenishmentService"
        assert saved.root_cause == "Config import deactivated supplier 8001."
        assert session.get(SupportTicket, "TKT-1001").status == TicketStatus.IN_PROGRESS


def test_log_evidence_keeps_the_exact_log_lines(incident, fake_agents):
    state = investigate(incident)
    with Session(incident.engine) as session:
        log_row = session.exec(
            select(IncidentEvidence).where(
                IncidentEvidence.incident_id == state.incident.incident_id, IncidentEvidence.source == "log_agent"
            )
        ).one()
    assert log_row.raw_excerpt == "line one\nline two"


def test_skip_summary_is_computed_from_the_real_log(incident, fake_agents):
    state = investigate(incident)
    assert [(status.warehouse_id, status.currently_skipped) for status in state.product_skips] == [(1, True), (2, True)]


def test_only_requested_investigations_run(incident, fake_agents):
    fake_agents["outputs"]["triage"] = make_triage(investigations=["logs"], check_deployments=False)
    investigate(incident)
    assert "database" not in fake_agents["calls"] and "configuration" not in fake_agents["calls"]


def test_deployment_check_runs_when_the_log_shows_it_used_to_work(incident, fake_agents):
    fake_agents["outputs"]["triage"] = make_triage(check_deployments=False)
    investigate(incident)
    assert "deployment" in fake_agents["calls"]


def test_deployment_check_is_skipped_without_a_reason(incident, fake_agents):
    fake_agents["outputs"]["triage"] = make_triage(check_deployments=False)
    fake_agents["outputs"]["log"] = make_log_findings(last_successful_run=False)
    investigate(incident)
    assert "deployment" not in fake_agents["calls"]


def test_knowledge_agent_gets_the_earlier_findings(incident, fake_agents):
    investigate(incident)
    earlier_findings = fake_agents["calls"]["knowledge"][3]
    assert earlier_findings[0] == "Log: NO_ELIGIBLE_SUPPLIER for 501 after a good run."
    assert any(finding.startswith("Configuration: ") for finding in earlier_findings)


def test_rca_gets_every_evidence_row_with_its_id(incident, fake_agents):
    investigate(incident)
    _, case_brief, evidence_rows, missing_steps = fake_agents["calls"]["rca"]
    assert [row.source for row in evidence_rows][0] == "triage_agent"
    assert all(row.evidence_id is not None for row in evidence_rows)
    assert missing_steps == []
    prompt = rca_agent.build_rca_prompt(case_brief, evidence_rows, missing_steps)
    assert f"[evidence_id {evidence_rows[0].evidence_id}] source=triage_agent" in prompt


def test_check_adds_a_warehouse_the_rca_left_out(incident, fake_agents):
    fake_agents["outputs"]["rca"] = make_rca([(501, 1, True)])

    state = investigate(incident)

    locations = [
        (location.warehouse_id, location.reported_by_customer, location.added_by_check)
        for location in state.rca.affected_locations
    ]
    assert locations == [(1, True, False), (2, False, True)]
    assert [location.warehouse_id for location in state.locations_added_by_check] == [2]
    with Session(incident.engine) as session:
        rca_row = session.exec(select(IncidentEvidence).where(IncidentEvidence.source == "rca_agent")).one()
    assert {"product_id": 501, "warehouse_id": 2, "reported_by_customer": False, "added_by_check": True} in (
        rca_row.details["affected_locations"]
    )


def test_check_adds_nothing_when_the_rca_is_complete(incident, fake_agents):
    state = investigate(incident)
    assert state.locations_added_by_check == []
    assert all(not location.added_by_check for location in state.rca.affected_locations)


def test_citations_of_unknown_evidence_are_dropped_with_a_warning(incident, fake_agents):
    rca = make_rca([(501, 1, True), (501, 2, False)])
    rca.supporting_evidence = [
        SupportingEvidence(evidence_id=2, source="log_agent", finding="NO_ELIGIBLE_SUPPLIER after a good run."),
        SupportingEvidence(evidence_id=9999, source="log_agent", finding="A row that does not exist."),
    ]
    fake_agents["outputs"]["rca"] = rca

    state = investigate(incident)

    assert [item.evidence_id for item in state.rca.supporting_evidence] == [2]
    assert state.rca_warnings == ["Dropped citation of evidence_id 9999: not an evidence row of this incident"]
    with Session(incident.engine) as session:
        rca_row = session.exec(select(IncidentEvidence).where(IncidentEvidence.source == "rca_agent")).one()
    assert rca_row.details["warnings"] == state.rca_warnings
    assert [item["evidence_id"] for item in rca_row.details["supporting_evidence"]] == [2]


def test_a_complete_rca_has_no_warnings(incident, fake_agents):
    state = investigate(incident)
    assert state.rca_warnings == []


def test_a_failing_investigation_agent_is_recorded_and_skipped(incident, fake_agents):
    fake_agents["outputs"]["configuration"] = MaxTurnsExceeded("too many turns")

    state = investigate(incident)

    assert state.failed_steps == ["configuration_agent"]
    assert state.rca is not None
    assert fake_agents["calls"]["rca"][3] == ["configuration_agent"]
    with Session(incident.engine) as session:
        failed_row = session.exec(
            select(IncidentEvidence).where(IncidentEvidence.source == "configuration_agent")
        ).one()
    assert failed_row.summary.startswith("FAILED: MaxTurnsExceeded")


def test_triage_failure_marks_the_incident_failed_and_reopens_the_ticket(incident, fake_agents):
    fake_agents["outputs"]["triage"] = MaxTurnsExceeded("too many turns")

    with pytest.raises(InvestigationFailedError, match="INC-1001: triage_agent failed"):
        investigate(incident)

    with Session(incident.engine) as session:
        assert session.exec(select(Incident)).one().status == IncidentStatus.INVESTIGATION_FAILED
        assert session.get(SupportTicket, "TKT-1001").status == TicketStatus.OPEN


def test_rca_failure_marks_the_incident_failed(incident, fake_agents):
    fake_agents["outputs"]["rca"] = MaxTurnsExceeded("too many turns")
    with pytest.raises(InvestigationFailedError, match="rca_agent failed"):
        investigate(incident)
    assert evidence_sources(incident.engine, "INC-1001")[-1] == "rca_agent"


def test_a_failed_incident_does_not_block_a_new_investigation(incident, fake_agents):
    fake_agents["outputs"]["triage"] = MaxTurnsExceeded("too many turns")
    with pytest.raises(InvestigationFailedError):
        investigate(incident)

    fake_agents["outputs"]["triage"] = make_triage()
    assert investigate(incident).incident.incident_number == "INC-1002"


def test_an_active_incident_blocks_a_second_investigation(incident, fake_agents):
    investigate(incident)
    with pytest.raises(ActiveIncidentError, match="INC-1001"):
        investigate(incident)


def test_unknown_ticket_is_rejected(incident, fake_agents):
    with pytest.raises(TicketNotFoundError):
        investigate_ticket(incident.engine, "TKT-9999", log_file=incident.log_file)
