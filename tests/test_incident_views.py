"""The dashboard's display helpers and a headless run of the app itself, against the Scenario 01 fixture."""

from functools import partial

import pytest
import streamlit as st
from sqlmodel import Session
from streamlit.testing.v1 import AppTest

from app import logging_setup
from app.config import PROJECT_ROOT
from app.database import engine as engine_module
from dashboard import incident_views as views
from support_agents.deployment_agent import DeploymentAssessment
from support_agents.rca_agent import SupportingEvidence
from tests.fakes import make_rca
from workflow import incident_workflow, remediation_workflow
from workflow.incident_workflow import investigate_ticket
from workflow.remediation_workflow import decide_action


def approve(incident):
    decide_action(
        incident.engine,
        "INC-1001",
        approve=True,
        decided_by="Priya",
        decision_note="Fix matches the RCA.",
        customer_confirmed=True,
        customer_confirmation_note="Confirmed on a call.",
        log_file=incident.log_file,
    )


@pytest.fixture
def investigated(incident, fake_agents):
    investigate_ticket(incident.engine, "TKT-1001", log_file=incident.log_file)
    return incident


def load_view(incident) -> views.IncidentView:
    with Session(incident.engine) as session:
        return views.load_incident_view(session, "INC-1001")


def test_ticket_list_shows_the_latest_incident(investigated):
    with Session(investigated.engine) as session:
        [row] = views.load_ticket_rows(session)
    assert (row.ticket_id, row.customer_name, row.incident_number) == ("TKT-1001", "Atlas Machinery", "INC-1001")
    assert row.incident_status == "AWAITING_APPROVAL"
    assert row.can_investigate is False


def test_a_ticket_without_an_incident_can_be_investigated(incident):
    with Session(incident.engine) as session:
        [row] = views.load_ticket_rows(session)
    assert (row.incident_number, row.can_investigate) == (None, True)


def test_evidence_is_grouped_by_source_in_order(investigated):
    groups = views.group_evidence_by_source(load_view(investigated))
    assert [group.source for group in groups][:3] == ["triage_agent", "log_agent", "log_skip_summary"]
    assert groups[0].label == "Triage Agent"


def test_the_timeline_is_in_time_order_and_covers_the_decision(investigated):
    approve(investigated)
    timeline = views.build_timeline(load_view(investigated))

    assert timeline[0].event == "INC-1001 opened"
    assert [entry.time for entry in timeline] == sorted(entry.time for entry in timeline)
    events = [entry.event for entry in timeline]
    assert "Approved by Priya" in events
    assert any(event.startswith("Fix executed: Reactivated supplier 8001") for event in events)
    assert events[-1] == "Incident resolved"


def test_locations_say_whether_the_customer_reported_them(incident, fake_agents):
    fake_agents["outputs"]["rca"] = make_rca([(501, 1, True)])
    investigate_ticket(incident.engine, "TKT-1001", log_file=incident.log_file)

    locations = views.location_rows(load_view(incident))

    assert [(row.warehouse_name, row.visibility, row.added_by_check) for row in locations] == [
        ("Bengaluru DC", "reported by customer", False),
        ("Pune DC", "not yet visible", True),
    ]


def test_supporting_evidence_is_paired_with_its_row(incident, fake_agents):
    rca = make_rca([(501, 1, True), (501, 2, False)])
    rca.supporting_evidence = [
        SupportingEvidence(evidence_id=2, source="log_agent", finding="NO_ELIGIBLE_SUPPLIER after a good run."),
    ]
    fake_agents["outputs"]["rca"] = rca
    investigate_ticket(incident.engine, "TKT-1001", log_file=incident.log_file)

    [item] = views.supporting_items(load_view(incident))

    assert item.evidence.evidence_id == 2
    assert item.evidence.source == "log_agent"


def test_ruled_out_deployments_come_from_the_deployment_agent(incident, fake_agents):
    fake_agents["outputs"]["deployment"] = fake_agents["outputs"]["deployment"].model_copy(
        update={
            "deployments": [
                deployment_assessment("ruled_out", "Replenishment still worked at 05:23:22 after it."),
                deployment_assessment("unrelated", "Different service."),
            ]
        }
    )
    investigate_ticket(incident.engine, "TKT-1001", log_file=incident.log_file)

    [ruled_out] = views.ruled_out_deployments(load_view(incident))

    assert (ruled_out.service_name, ruled_out.version) == ("ReplenishmentService", "2.4.0")
    assert ruled_out.reason.startswith("Replenishment still worked")


def deployment_assessment(assessment: str, reason: str) -> DeploymentAssessment:
    return DeploymentAssessment(
        deployment_id=3,
        service_name="ReplenishmentService",
        version="2.4.0",
        deployed_at_utc="2026-10-13 04:53:21",
        change_summary="Refactored supplier eligibility logic",
        assessment=assessment,
        reason=reason,
    )


def test_the_confirmation_question_comes_from_the_proposal(investigated):
    assert views.confirmation_question(load_view(investigated)).startswith("Was removing")


def test_display_helpers_never_import_streamlit():
    assert "streamlit" not in views.__dict__


def build_dashboard(incident, monkeypatch) -> AppTest:
    """The real app, run headless against the SQLite fixture instead of Aiven, reading the fixture's log."""
    monkeypatch.setattr(engine_module, "get_engine", lambda: incident.engine)
    monkeypatch.setattr(logging_setup, "configure_logging", lambda: None)
    # The app relies on the default log file, so point the workflows it calls at the fixture's temporary log.
    monkeypatch.setattr(
        incident_workflow, "investigate_ticket", partial(investigate_ticket, log_file=incident.log_file)
    )
    monkeypatch.setattr(remediation_workflow, "decide_action", partial(decide_action, log_file=incident.log_file))
    st.cache_resource.clear()
    return AppTest.from_file(str(PROJECT_ROOT / "dashboard" / "streamlit_app.py"), default_timeout=30)


@pytest.fixture
def dashboard(investigated, monkeypatch):
    return build_dashboard(investigated, monkeypatch)


def widget(widgets, label: str):
    [match] = [found for found in widgets if found.label == label]
    return match


def click(app: AppTest, label: str) -> AppTest:
    return widget(app.button, label).click().run()


def test_the_dashboard_renders_the_ticket_list_and_incident(dashboard):
    app = dashboard.run()

    assert not app.exception
    assert app.title[0].value == "SupportOps AI"
    assert app.selectbox(key="incident_selector").value == "INC-1001"
    headers = [header.value for header in app.header]
    assert "Tickets" in headers and "INC-1001: AWAITING_APPROVAL" in headers
    warnings = [warning.value for warning in app.warning]
    assert any(text.startswith("Ask the customer first") for text in warnings)


def test_investigate_and_approve_through_the_dashboard(incident, fake_agents, monkeypatch):
    app = build_dashboard(incident, monkeypatch).run()

    app = click(app, "Investigate")
    assert not app.exception
    assert "INC-1001 is now AWAITING_APPROVAL" in [message.value for message in app.success]

    widget(app.text_input, "Your name").input("Priya")
    widget(app.text_area, "Note").input("Fix matches the RCA.")
    widget(app.checkbox, "The customer confirmed the change was unintended").check()
    widget(app.text_area, "How and when the customer confirmed").input("Atlas planner confirmed on a call.")
    app = click(app, "Approve")

    assert not app.exception
    assert "INC-1001 is now RESOLVED" in [message.value for message in app.success]
    assert "INC-1001: RESOLVED" in [header.value for header in app.header]
    assert app.text[-1].value.rstrip().endswith("Syncora Systems Support")
