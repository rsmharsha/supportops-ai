"""The orchestrator with every agent replaced by a fake, so these tests make no LLM calls."""

import pytest
from agents import MaxTurnsExceeded
from sqlmodel import Session, select

from app.knowledge_store import make_incident_uid
from app.models.support import (
    ApprovalStatus,
    Incident,
    IncidentAction,
    IncidentEvidence,
    IncidentStatus,
    SupportTicket,
    TicketStatus,
)
from support_agents import rca_agent
from support_agents.rca_agent import SupportingEvidence
from support_agents.remediation_agent import ReactivateSupplierParameters
from tests.fakes import make_log_findings, make_proposal, make_rca, make_triage
from workflow.incident_workflow import (
    ActiveIncidentError,
    InvestigationFailedError,
    TicketNotFoundError,
    investigate_ticket,
)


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
        "remediation_agent",
    ]
    with Session(incident.engine) as session:
        saved = session.get(Incident, state.incident.incident_id)
        assert (saved.status, saved.category, saved.severity) == (
            IncidentStatus.AWAITING_APPROVAL,
            "replenishment",
            "high",
        )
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
    assert evidence_rows[0].source == "triage_agent"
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


def get_remediation_evidence(engine) -> IncidentEvidence:
    with Session(engine) as session:
        return session.exec(select(IncidentEvidence).where(IncidentEvidence.source == "remediation_agent")).one()


def test_a_valid_proposal_becomes_a_pending_action(incident, fake_agents):
    state = investigate(incident)

    with Session(incident.engine) as session:
        action = session.exec(select(IncidentAction)).one()
    assert action.approval_status == ApprovalStatus.PENDING
    assert action.parameters == {
        "action": "reactivate_supplier_mapping",
        "product_id": 501,
        "supplier_id": 8001,
        "product_supplier_id": 1,
    }
    assert (action.risk_level, action.requires_customer_confirmation) == ("low", True)
    assert action.verification_plan == [
        "Product 501 at warehouse 1: a GENERATED recommendation of 70 and RECOMMENDATION_GENERATED in the rerun log",
        (
            "Product 501 at warehouse 2: no recommendation, because stock already covers the target, "
            "and NO_REPLENISHMENT_NEEDED in the rerun log"
        ),
    ]
    # The agent's own plan is kept in the evidence row.
    assert get_remediation_evidence(incident.engine).details["verification_plan"] == [
        "Bengaluru DC: recommendation of 70",
        "Pune DC: no recommendation needed",
    ]
    assert state.remediation_action.action_id == action.action_id


def test_customer_confirmation_is_forced_when_the_customer_caused_it(incident, fake_agents):
    fake_agents["outputs"]["remediation"] = make_proposal(requires_customer_confirmation=False)

    investigate(incident)

    with Session(incident.engine) as session:
        assert session.exec(select(IncidentAction)).one().requires_customer_confirmation is True
    assert get_remediation_evidence(incident.engine).details["confirmation_forced_by_check"] is True


def test_no_allowed_action_hands_the_incident_to_a_human(incident, fake_agents):
    fake_agents["outputs"]["remediation"] = make_proposal(
        action_type="no_allowed_action", parameters=None, description="The forecast job must be rerun by hand."
    )

    state = investigate(incident)

    assert state.incident.status == IncidentStatus.NEEDS_MANUAL_ACTION
    assert get_remediation_evidence(incident.engine).summary.startswith("No allowed action:")
    with Session(incident.engine) as session:
        assert session.exec(select(IncidentAction)).all() == []
    with pytest.raises(ActiveIncidentError, match="NEEDS_MANUAL_ACTION"):
        investigate(incident)


def test_a_proposal_for_another_customers_product_fails_the_investigation(incident, fake_agents):
    fake_agents["outputs"]["remediation"] = make_proposal(
        parameters=ReactivateSupplierParameters(product_id=601, supplier_id=8101)
    )

    with pytest.raises(InvestigationFailedError, match="remediation_agent failed"):
        investigate(incident)

    with Session(incident.engine) as session:
        assert session.exec(select(Incident)).one().status == IncidentStatus.INVESTIGATION_FAILED
        assert session.exec(select(IncidentAction)).all() == []


def test_a_proposal_for_an_active_mapping_fails_the_investigation(incident, fake_agents):
    fake_agents["outputs"]["remediation"] = make_proposal(
        parameters=ReactivateSupplierParameters(product_id=502, supplier_id=8002)
    )
    with pytest.raises(InvestigationFailedError, match="remediation_agent failed"):
        investigate(incident)


def test_a_failing_remediation_agent_fails_the_investigation(incident, fake_agents):
    fake_agents["outputs"]["remediation"] = MaxTurnsExceeded("too many turns")
    with pytest.raises(InvestigationFailedError, match="remediation_agent failed"):
        investigate(incident)


def test_agents_know_which_incident_they_are_investigating(incident, fake_agents):
    state = investigate(incident)
    knowledge_context = fake_agents["calls"]["knowledge"][0]
    assert knowledge_context.incident_uid == make_incident_uid("INC-1001", state.incident.created_at)


def test_confirmation_is_required_when_the_history_shows_a_customer_change(incident, fake_agents):
    # Live, the agents once missed that the import was the customer's own. The change history decides, not them.
    rca = make_rca([(501, 1, True), (501, 2, False)])
    rca.caused_by_customer_change = False
    fake_agents["outputs"]["rca"] = rca
    fake_agents["outputs"]["remediation"] = make_proposal(requires_customer_confirmation=False)

    investigate(incident)

    with Session(incident.engine) as session:
        assert session.exec(select(IncidentAction)).one().requires_customer_confirmation is True
    details = get_remediation_evidence(incident.engine).details
    assert (details["customer_change_in_history"], details["confirmation_forced_by_check"]) == (True, True)
    assert details["customer_confirmation_question"].startswith("Was removing")


def test_a_forced_confirmation_gets_a_standard_question(incident, fake_agents):
    fake_agents["outputs"]["remediation"] = make_proposal(
        requires_customer_confirmation=False, customer_confirmation_question=None
    )
    investigate(incident)
    question = get_remediation_evidence(incident.engine).details["customer_confirmation_question"]
    assert question == "Was the configuration change that deactivated this supplier mapping unintended?"
