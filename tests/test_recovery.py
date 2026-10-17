"""Interrupted runs and stuck incidents: nothing may be left in a state that blocks the ticket or hides a fix."""

from datetime import timedelta

import pytest
from sqlmodel import Session, select

from app.models.business import DemandForecast
from app.models.support import (
    ActionType,
    ApprovalStatus,
    ExecutionStatus,
    Incident,
    IncidentAction,
    IncidentEvidence,
    IncidentStatus,
    SupportTicket,
    TicketStatus,
)
from support_agents.communication_agent import CustomerReply
from tests.fakes import GOOD_REPLY, make_log_findings
from tools.remediation_tools import find_supplier_mapping
from workflow import remediation_workflow, resolution_workflow
from workflow.incident_workflow import investigate_ticket, open_incident
from workflow.recovery import RecoveryError, find_stuck_incidents, mark_stuck_incident_failed
from workflow.remediation_workflow import decide_action
from workflow.resolution_workflow import resolve_incident


class SimulatedStop(BaseException):
    """Like Streamlit's StopException and Ctrl+C: a BaseException that normal error handling never catches."""


def raise_stop(*args, **kwargs):
    raise SimulatedStop()


def approve(incident):
    return decide_action(
        incident.engine,
        "INC-1001",
        approve=True,
        decided_by="Priya",
        decision_note="Fix matches the RCA.",
        customer_confirmed=True,
        customer_confirmation_note="Confirmed on a call.",
        log_file=incident.log_file,
    )


def investigate(incident):
    return investigate_ticket(incident.engine, "TKT-1001", log_file=incident.log_file)


def load(engine):
    with Session(engine) as session:
        incident = session.exec(select(Incident).where(Incident.incident_number == "INC-1001")).one()
        action = session.exec(
            select(IncidentAction).where(IncidentAction.action_type == ActionType.REMEDIATION)
        ).first()
        workflow_rows = session.exec(select(IncidentEvidence).where(IncidentEvidence.source == "workflow")).all()
        ticket = session.get(SupportTicket, "TKT-1001")
        mapping_active = find_supplier_mapping(session, 101, 501, 8001).is_active
        return incident, action, list(workflow_rows), ticket, mapping_active


def test_an_interrupted_investigation_frees_the_ticket(incident, fake_agents):
    fake_agents["outputs"]["log"] = SimulatedStop()

    with pytest.raises(SimulatedStop):
        investigate(incident)

    incident_row, _, workflow_rows, ticket, _ = load(incident.engine)
    assert incident_row.status == IncidentStatus.INVESTIGATION_FAILED
    assert ticket.status == TicketStatus.OPEN
    assert workflow_rows[0].summary.startswith("INTERRUPTED: the investigation stopped before it finished")

    fake_agents["outputs"]["log"] = make_log_findings()
    assert investigate(incident).incident.incident_number == "INC-1002"


def test_an_approval_interrupted_before_the_fix_waits_for_a_new_decision(incident, fake_agents, monkeypatch):
    investigate(incident)
    monkeypatch.setattr(remediation_workflow, "reactivate_supplier_mapping", raise_stop)

    with pytest.raises(SimulatedStop):
        approve(incident)

    incident_row, action, workflow_rows, _, mapping_active = load(incident.engine)
    assert incident_row.status == IncidentStatus.AWAITING_APPROVAL
    assert (action.approval_status, action.decided_by, action.execution_status) == (
        ApprovalStatus.PENDING,
        None,
        ExecutionStatus.NOT_STARTED,
    )
    assert mapping_active is False
    assert "the approval by Priya was interrupted" in workflow_rows[0].summary

    monkeypatch.undo()
    assert approve(incident).final_status == IncidentStatus.RESOLVED


def test_an_approval_interrupted_after_the_fix_is_finished_by_resolve(incident, fake_agents, monkeypatch):
    investigate(incident)
    monkeypatch.setattr(remediation_workflow, "validate_fix", raise_stop)

    with pytest.raises(SimulatedStop):
        approve(incident)

    incident_row, action, workflow_rows, _, mapping_active = load(incident.engine)
    assert incident_row.status == IncidentStatus.REMEDIATING
    assert (action.execution_status, mapping_active) == (ExecutionStatus.SUCCESS, True)
    assert workflow_rows[0].details == {"interrupted": True, "stage": "after_fix"}

    finished = resolve_incident(incident.engine, "INC-1001", log_file=incident.log_file)

    assert finished.validation.passed is True
    assert finished.final_status == IncidentStatus.RESOLVED
    assert finished.reply is not None


def test_an_interrupted_reply_keeps_the_validation_and_is_finished_later(incident, fake_agents):
    investigate(incident)
    fake_agents["outputs"]["communication"] = SimulatedStop()

    with pytest.raises(SimulatedStop):
        approve(incident)

    incident_row, _, workflow_rows, _, _ = load(incident.engine)
    assert incident_row.status == IncidentStatus.REMEDIATING
    assert workflow_rows[0].details["stage"] == "after_fix"

    fake_agents["outputs"]["communication"] = CustomerReply(body=GOOD_REPLY)
    finished = resolve_incident(incident.engine, "INC-1001", log_file=incident.log_file)
    assert finished.final_status == IncidentStatus.RESOLVED
    # The earlier validation already passed, so finishing does not validate again.
    assert finished.validation is None


def test_finishing_a_fix_whose_fresh_validation_fails_reopens_it(incident, fake_agents, monkeypatch):
    investigate(incident)
    monkeypatch.setattr(remediation_workflow, "validate_fix", raise_stop)
    with pytest.raises(SimulatedStop):
        approve(incident)
    with Session(incident.engine) as session:
        forecast = session.exec(
            select(DemandForecast).where(DemandForecast.product_id == 501, DemandForecast.warehouse_id == 1)
        ).one()
        session.delete(forecast)
        session.commit()

    finished = resolve_incident(incident.engine, "INC-1001", log_file=incident.log_file)

    assert finished.validation.passed is False
    assert finished.final_status == IncidentStatus.REOPENED


def test_a_hard_kill_after_approval_is_undone_by_finish(incident, fake_agents):
    investigate(incident)
    # What a killed process leaves behind: approved and REMEDIATING, but the fix never ran.
    with Session(incident.engine) as session:
        action = session.exec(select(IncidentAction).where(IncidentAction.action_type == ActionType.REMEDIATION)).one()
        action.approval_status = ApprovalStatus.APPROVED
        action.decided_by = "Priya"
        session.exec(select(Incident)).one().status = IncidentStatus.REMEDIATING
        session.commit()

    finished = resolve_incident(incident.engine, "INC-1001", log_file=incident.log_file)

    assert finished.final_status == IncidentStatus.AWAITING_APPROVAL
    assert "never ran" in finished.note
    _, action, _, _, mapping_active = load(incident.engine)
    assert (action.approval_status, mapping_active) == (ApprovalStatus.PENDING, False)


def open_investigating_incident(incident) -> Incident:
    with Session(incident.engine, expire_on_commit=False) as session:
        return open_incident(session, session.get(SupportTicket, "TKT-1001"))


def test_only_old_investigations_count_as_stuck(incident):
    opened = open_investigating_incident(incident)

    assert find_stuck_incidents(incident.session, now=opened.created_at + timedelta(minutes=10)) == []
    [stuck] = find_stuck_incidents(incident.session, now=opened.created_at + timedelta(minutes=16))
    assert (stuck.incident_number, stuck.recovery, stuck.minutes_stuck) == ("INC-1001", "mark_failed", 16)


def test_a_young_investigation_cannot_be_marked_failed(incident):
    opened = open_investigating_incident(incident)
    with pytest.raises(RecoveryError, match="may still be running"):
        mark_stuck_incident_failed(incident.engine, "INC-1001", now=opened.created_at + timedelta(minutes=5))


def test_marking_a_stuck_investigation_frees_the_ticket(incident):
    opened = open_investigating_incident(incident)

    mark_stuck_incident_failed(incident.engine, "INC-1001", now=opened.created_at + timedelta(minutes=20))

    incident_row, _, workflow_rows, ticket, _ = load(incident.engine)
    assert (incident_row.status, ticket.status) == (IncidentStatus.INVESTIGATION_FAILED, TicketStatus.OPEN)
    assert workflow_rows[0].summary.startswith("Marked as failed after 20 minutes")


def test_a_stuck_remediation_points_to_finish_instead(incident, fake_agents, monkeypatch):
    investigate(incident)
    monkeypatch.setattr(remediation_workflow, "validate_fix", raise_stop)
    with pytest.raises(SimulatedStop):
        approve(incident)
    _, action, _, _, _ = load(incident.engine)

    [stuck] = find_stuck_incidents(incident.session, now=action.decided_at + timedelta(minutes=30))
    assert (stuck.status, stuck.recovery) == (IncidentStatus.REMEDIATING, "finish")
    with pytest.raises(RecoveryError, match="Use Finish incident instead"):
        mark_stuck_incident_failed(incident.engine, "INC-1001", now=action.decided_at + timedelta(minutes=30))


def test_resolution_workflow_uses_the_shared_recovery_helpers():
    assert resolution_workflow.undo_unexecuted_approval is remediation_workflow.undo_unexecuted_approval
