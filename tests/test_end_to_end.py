"""Scenario 01 from the broken lab to a resolved, indexed incident, as one flow.

Three variants share the same flow: SQLite with fakes (always), real MySQL with fakes (needs TEST_DATABASE_URL), and
real agents (only with `pytest -m live`, because it costs money and its output varies).
"""

import os
from pathlib import Path

import pytest
from sqlalchemy import Engine
from sqlalchemy.engine import make_url
from sqlmodel import Session, SQLModel, select

from app.config import ConfigError, get_agent_model, get_test_database_url
from app.database.engine import create_mysql_engine
from app.models.common import utc_now
from app.models.configuration import ChangeSource, ConfigurationChange
from app.models.support import Incident, IncidentEvidence, IncidentStatus, SupportTicket, TicketStatus
from scripts.reset_environment import drop_all_tables
from simulations.scenario_01_supplier_inactive import play_scenario
from simulations.seed_data import seed_database
from tests.conftest import create_sqlite_engine
from tests.fakes import FakeIndex
from tools.remediation_tools import find_supplier_mapping
from workflow import resolution_workflow
from workflow.incident_workflow import IncidentState, investigate_ticket
from workflow.remediation_workflow import DecisionOutcome, decide_action

EXPECTED_SOURCES_IN_ORDER = [
    "triage_agent",
    "log_agent",
    "log_skip_summary",
    "database_agent",
    "configuration_agent",
    "deployment_agent",
    "knowledge_agent",
    "rca_agent",
    "remediation_agent",
    "validation",
    "communication_agent",
    "incident_indexing",
]


def run_scenario_01_end_to_end(
    engine: Engine, log_file: Path, pause_seconds: float
) -> tuple[IncidentState, DecisionOutcome]:
    """Break the lab, investigate the ticket, and approve the proposed fix with the customer's confirmation."""
    with Session(engine) as session:
        seed_database(session, utc_now())
        play_scenario(session, pause_seconds=pause_seconds)

    state = investigate_ticket(engine, "TKT-1001", log_file=log_file)
    assert state.incident.status == IncidentStatus.AWAITING_APPROVAL

    outcome = decide_action(
        engine,
        state.incident.incident_number,
        approve=True,
        decided_by="End-to-end test",
        decision_note="The RCA and the proposed fix match.",
        customer_confirmed=True,
        customer_confirmation_note="Customer confirmed the import change was unintended.",
        log_file=log_file,
    )
    return state, outcome


def check_validation_passed_everywhere(outcome: DecisionOutcome) -> None:
    assert outcome.validation.passed is True
    checks = {check.warehouse_id: check for check in outcome.validation.checks}
    assert (checks[1].expected_qty, checks[1].found_qty, checks[1].log_code) == (70, 70, "RECOMMENDATION_GENERATED")
    assert (checks[2].expected_qty, checks[2].log_code) == (0, "NO_REPLENISHMENT_NEEDED")


def check_fully_resolved(engine: Engine, outcome: DecisionOutcome, knowledge_index: FakeIndex) -> None:
    assert outcome.final_status == IncidentStatus.RESOLVED
    check_validation_passed_everywhere(outcome)

    with Session(engine) as session:
        incident = session.exec(select(Incident).where(Incident.incident_number == outcome.incident_number)).one()
        assert incident.resolved_at is not None and incident.customer_reply
        assert session.get(SupportTicket, incident.ticket_id).status == TicketStatus.RESOLVED
        assert find_supplier_mapping(session, 101, 501, 8001).is_active is True

        [admin_change] = session.exec(
            select(ConfigurationChange).where(ConfigurationChange.change_source == ChangeSource.ADMIN)
        ).all()
        assert admin_change.changed_by == f"End-to-end test via SupportOps AI {incident.incident_number}"

        sources = [
            row.source
            for row in session.exec(
                select(IncidentEvidence)
                .where(IncidentEvidence.incident_id == incident.incident_id)
                .order_by(IncidentEvidence.evidence_id)
            ).all()
        ]
    assert sources == EXPECTED_SOURCES_IN_ORDER

    [(namespace, [vector])] = knowledge_index.upserts
    assert namespace == "resolved_incidents"
    assert vector["metadata"]["customer_id"] == 101


def test_scenario_01_end_to_end_on_sqlite(temporary_log, fake_agents):
    engine = create_sqlite_engine()
    _, outcome = run_scenario_01_end_to_end(engine, temporary_log, pause_seconds=0)
    check_fully_resolved(engine, outcome, fake_agents["index"])


def same_database(first_url: str, second_url: str) -> bool:
    first, second = make_url(first_url), make_url(second_url)
    return (first.host, first.port, first.database) == (second.host, second.port, second.database)


@pytest.fixture
def test_mysql_engine():
    """The separate test database from TEST_DATABASE_URL, rebuilt from the models. Never the demo database."""
    test_database_url = get_test_database_url()
    if test_database_url is None:
        pytest.skip("TEST_DATABASE_URL is not set, so the real MySQL end-to-end test is skipped")
    demo_database_url = os.getenv("DATABASE_URL", "").strip()
    if demo_database_url and same_database(test_database_url, demo_database_url):
        pytest.fail("TEST_DATABASE_URL points at the demo database in DATABASE_URL; use a separate *_test database")

    engine = create_mysql_engine(test_database_url)
    if not (engine.url.database or "").endswith("_test"):
        pytest.fail(f"The test database must be named *_test, got '{engine.url.database}'")
    drop_all_tables(engine)
    SQLModel.metadata.create_all(engine)
    yield engine
    engine.dispose()


def test_scenario_01_end_to_end_on_real_mysql(test_mysql_engine, temporary_log, fake_agents):
    # Whole-second timestamps in MySQL need real pauses, so the steps keep their order.
    _, outcome = run_scenario_01_end_to_end(test_mysql_engine, temporary_log, pause_seconds=2)
    check_fully_resolved(test_mysql_engine, outcome, fake_agents["index"])


@pytest.mark.live
def test_scenario_01_with_real_agents(temporary_log, monkeypatch):
    """Real OpenAI agents and real knowledge search. Writes go to a fake index, never to a real namespace."""
    try:
        get_agent_model()
    except ConfigError as error:
        pytest.skip(f"Live test needs the OpenAI and Pinecone settings: {error}")
    knowledge_index = FakeIndex()
    monkeypatch.setattr(resolution_workflow, "get_knowledge_index", lambda: knowledge_index)

    engine = create_sqlite_engine()
    state, outcome = run_scenario_01_end_to_end(engine, temporary_log, pause_seconds=0)

    assert state.rca.root_cause_type == "configuration_change"
    ruled_out_versions = [
        deployment.version
        for deployment in state.deployment_findings.deployments
        if deployment.assessment == "ruled_out"
    ]
    assert "2.4.0" in ruled_out_versions
    assert any("2.4.0" in cause.candidate + cause.reason for cause in state.rca.ruled_out)
    assert {location.warehouse_id for location in state.rca.affected_locations} == {1, 2}
    check_validation_passed_everywhere(outcome)
    assert all(upsert_namespace == "resolved_incidents" for upsert_namespace, _ in knowledge_index.upserts)
