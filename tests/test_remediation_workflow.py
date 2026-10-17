"""Deciding on a proposed fix: approval rules, the real fix, the real replenishment rerun and validation."""

import pytest
from sqlmodel import Session, select

from app.models.business import DemandForecast
from app.models.configuration import ChangeSource, ConfigurationChange
from app.models.support import (
    ActionType,
    ApprovalStatus,
    ExecutionStatus,
    IncidentAction,
    IncidentEvidence,
    IncidentStatus,
    SupportTicket,
    TicketStatus,
)
from app.services import replenishment_service
from tests.fakes import make_proposal, make_rca
from tools.remediation_tools import find_supplier_mapping
from workflow import validation
from workflow.incident_workflow import investigate_ticket
from workflow.remediation_workflow import DecisionError, decide_action


@pytest.fixture
def awaiting_approval(incident, fake_agents):
    """Scenario 01 investigated with fake agents, so INC-1001 is waiting for a decision."""
    investigate_ticket(incident.engine, "TKT-1001", log_file=incident.log_file)
    return incident


def approve(incident, **changes):
    arguments = {
        "approve": True,
        "decided_by": "Priya",
        "decision_note": "Fix matches the RCA.",
        "customer_confirmed": True,
        "customer_confirmation_note": "Atlas planner confirmed on a call that removing 8001 was a mistake.",
        "log_file": incident.log_file,
    }
    return decide_action(incident.engine, "INC-1001", **(arguments | changes))


def reject(incident):
    return decide_action(
        incident.engine, "INC-1001", approve=False, decided_by="Priya", decision_note="Customer wants a new supplier."
    )


def remediation_action(engine) -> IncidentAction:
    with Session(engine) as session:
        return session.exec(select(IncidentAction).where(IncidentAction.action_type == ActionType.REMEDIATION)).one()


def mapping_is_active(engine) -> bool:
    with Session(engine) as session:
        return find_supplier_mapping(session, 101, 501, 8001).is_active


def admin_changes(engine) -> list[ConfigurationChange]:
    with Session(engine) as session:
        statement = select(ConfigurationChange).where(ConfigurationChange.change_source == ChangeSource.ADMIN)
        return list(session.exec(statement).all())


def test_approving_fixes_and_validates_every_location(awaiting_approval):
    outcome = approve(awaiting_approval)

    # A passed validation goes straight on to the reply and resolution.
    assert outcome.final_status == IncidentStatus.RESOLVED
    assert outcome.validation.passed is True
    checks = {check.warehouse_id: check for check in outcome.validation.checks}
    assert (checks[1].expected_qty, checks[1].found_qty, checks[1].log_code) == (70, 70, "RECOMMENDATION_GENERATED")
    assert (checks[2].expected_qty, checks[2].found_qty, checks[2].log_code) == (0, None, "NO_REPLENISHMENT_NEEDED")
    assert mapping_is_active(awaiting_approval.engine) is True


def test_approval_records_the_decision_and_the_confirmation(awaiting_approval):
    approve(awaiting_approval)

    action = remediation_action(awaiting_approval.engine)
    assert (action.approval_status, action.decided_by, action.execution_status) == (
        ApprovalStatus.APPROVED,
        "Priya",
        ExecutionStatus.SUCCESS,
    )
    assert action.customer_confirmed is True
    assert action.customer_confirmation_note.startswith("Atlas planner confirmed")
    assert action.execution_result.startswith("Reactivated supplier 8001 for product 501")


def test_the_fix_has_its_own_audit_row(awaiting_approval):
    approve(awaiting_approval)
    [change] = admin_changes(awaiting_approval.engine)
    assert (change.field_name, change.old_value, change.new_value) == ("is_active", "0", "1")
    assert change.changed_by == "Priya via SupportOps AI INC-1001"


def test_validation_is_saved_as_evidence_and_as_an_action(awaiting_approval):
    approve(awaiting_approval)
    with Session(awaiting_approval.engine) as session:
        evidence = session.exec(select(IncidentEvidence).where(IncidentEvidence.source == "validation")).one()
        validation_action = session.exec(
            select(IncidentAction).where(IncidentAction.action_type == ActionType.VALIDATION)
        ).one()
    assert evidence.summary.startswith("PASS: 2 of 2 locations")
    assert len(evidence.details["checks"]) == 2
    assert (validation_action.approval_status, validation_action.execution_status) == (
        ApprovalStatus.NOT_REQUIRED,
        ExecutionStatus.SUCCESS,
    )


def test_approving_without_customer_confirmation_is_refused(awaiting_approval):
    with pytest.raises(DecisionError, match="customer's confirmation"):
        approve(awaiting_approval, customer_confirmed=False, customer_confirmation_note=None)

    assert remediation_action(awaiting_approval.engine).approval_status == ApprovalStatus.PENDING
    assert mapping_is_active(awaiting_approval.engine) is False


def test_a_confirmation_flag_without_a_note_is_refused(awaiting_approval):
    with pytest.raises(DecisionError, match="customer's confirmation"):
        approve(awaiting_approval, customer_confirmation_note=None)


def test_no_confirmation_needed_when_the_customer_did_not_cause_it(incident, fake_agents):
    # Make the deactivation a Syncora system change, so neither the agents nor the history point at the customer.
    with Session(incident.engine) as session:
        deactivation = session.exec(
            select(ConfigurationChange).where(ConfigurationChange.field_name == "is_active")
        ).one()
        deactivation.change_source = ChangeSource.SYSTEM
        session.commit()
    rca = make_rca([(501, 1, True), (501, 2, False)])
    rca.caused_by_customer_change = False
    fake_agents["outputs"]["rca"] = rca
    fake_agents["outputs"]["remediation"] = make_proposal(requires_customer_confirmation=False)
    investigate_ticket(incident.engine, "TKT-1001", log_file=incident.log_file)

    outcome = approve(incident, customer_confirmed=False, customer_confirmation_note=None)

    assert outcome.validation.passed is True
    assert remediation_action(incident.engine).customer_confirmed is None


def test_approving_twice_is_refused_and_changes_nothing(awaiting_approval):
    approve(awaiting_approval)

    with pytest.raises(DecisionError, match="already decided"):
        approve(awaiting_approval)

    assert len(admin_changes(awaiting_approval.engine)) == 1
    with Session(awaiting_approval.engine) as session:
        assert len(session.exec(select(IncidentEvidence).where(IncidentEvidence.source == "validation")).all()) == 1


def test_rejecting_stops_the_incident_and_reopens_the_ticket(awaiting_approval):
    outcome = reject(awaiting_approval)

    assert outcome.final_status == IncidentStatus.REJECTED
    action = remediation_action(awaiting_approval.engine)
    assert (action.approval_status, action.decision_note) == (ApprovalStatus.REJECTED, "Customer wants a new supplier.")
    assert mapping_is_active(awaiting_approval.engine) is False
    with Session(awaiting_approval.engine) as session:
        assert session.get(SupportTicket, "TKT-1001").status == TicketStatus.OPEN


def test_approving_after_a_reject_is_refused(awaiting_approval):
    reject(awaiting_approval)

    with pytest.raises(DecisionError, match="already decided"):
        approve(awaiting_approval)

    assert mapping_is_active(awaiting_approval.engine) is False
    assert admin_changes(awaiting_approval.engine) == []


def test_an_already_fixed_mapping_is_left_alone_but_still_validated(awaiting_approval):
    with Session(awaiting_approval.engine) as session:
        find_supplier_mapping(session, 101, 501, 8001).is_active = True
        session.commit()

    outcome = approve(awaiting_approval)

    assert outcome.remediation_result.changed is False
    assert remediation_action(awaiting_approval.engine).execution_result.startswith(
        "Mapping already active, no change made"
    )
    assert admin_changes(awaiting_approval.engine) == []
    assert outcome.validation.passed is True


def test_a_failed_validation_reopens_the_incident(awaiting_approval):
    # Without a forecast the rerun logs FORECAST_MISSING at Bengaluru DC instead of a recommendation.
    with Session(awaiting_approval.engine) as session:
        forecast = session.exec(
            select(DemandForecast).where(DemandForecast.product_id == 501, DemandForecast.warehouse_id == 1)
        ).one()
        session.delete(forecast)
        session.commit()

    outcome = approve(awaiting_approval)

    assert outcome.validation.passed is False
    assert outcome.final_status == IncidentStatus.REOPENED
    with Session(awaiting_approval.engine) as session:
        evidence = session.exec(select(IncidentEvidence).where(IncidentEvidence.source == "validation")).one()
    assert evidence.summary.startswith("FAIL: 1 of 2 locations")


def test_a_fix_that_cannot_run_reopens_the_incident(awaiting_approval):
    # The mapping is removed between the proposal and the approval, so the approved fix has nothing to reactivate.
    with Session(awaiting_approval.engine) as session:
        session.delete(find_supplier_mapping(session, 101, 501, 8001))
        session.commit()

    outcome = approve(awaiting_approval)

    assert outcome.final_status == IncidentStatus.REOPENED
    assert outcome.validation is None
    action = remediation_action(awaiting_approval.engine)
    assert action.approval_status == ApprovalStatus.APPROVED
    assert action.execution_status == ExecutionStatus.FAILED
    assert action.execution_result == "Supplier 8001 is not mapped to product 501 for customer 101"
    assert action.executed_at is not None
    assert admin_changes(awaiting_approval.engine) == []


def test_validation_uses_the_services_formula():
    assert validation.calculate_recommended_qty is replenishment_service.calculate_recommended_qty


def test_unknown_incident_is_rejected(awaiting_approval):
    with pytest.raises(DecisionError, match="INC-9999 not found"):
        decide_action(awaiting_approval.engine, "INC-9999", approve=True, decided_by="Priya", decision_note="x")
