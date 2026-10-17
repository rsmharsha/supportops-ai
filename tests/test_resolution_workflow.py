"""Customer reply, resolution and indexing after a validated fix. Agents, embeddings and Pinecone are faked."""

from datetime import timedelta

import pytest
from agents import MaxTurnsExceeded
from sqlmodel import Session, select

from app.models.support import Incident, IncidentEvidence, IncidentStatus, SupportTicket, TicketStatus
from support_agents.communication_agent import CustomerReply
from tests.fakes import GOOD_REPLY
from workflow import resolution_workflow
from workflow.incident_workflow import investigate_ticket
from workflow.remediation_workflow import decide_action
from workflow.resolution_workflow import (
    ResolutionError,
    build_customer_brief,
    build_incident_document,
    check_reply,
    index_resolved_incident,
    resolve_incident,
)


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


@pytest.fixture
def resolved(incident, fake_agents):
    """Scenario 01 investigated, approved, validated and resolved, all with fakes."""
    investigate_ticket(incident.engine, "TKT-1001", log_file=incident.log_file)
    approve(incident)
    return incident


def load_incident(session: Session) -> Incident:
    return session.exec(select(Incident).where(Incident.incident_number == "INC-1001")).one()


def evidence_rows(session: Session, source: str) -> list[IncidentEvidence]:
    return list(session.exec(select(IncidentEvidence).where(IncidentEvidence.source == source)).all())


def test_a_good_reply_resolves_the_incident_and_the_ticket(resolved):
    with Session(resolved.engine) as session:
        incident = load_incident(session)
        assert incident.status == IncidentStatus.RESOLVED
        assert incident.resolved_at is not None
        assert incident.customer_reply == GOOD_REPLY
        assert session.get(SupportTicket, "TKT-1001").status == TicketStatus.RESOLVED
        [communication] = evidence_rows(session, "communication_agent")
    assert communication.summary == "Customer reply accepted"
    assert communication.details["attempts"][0]["problems"] == []


def test_the_brief_only_holds_customer_safe_facts(resolved):
    with Session(resolved.engine) as session:
        brief = build_customer_brief(session, load_incident(session))

    assert brief.customer_name == "Atlas Machinery"
    assert brief.part_number == "BRK-102"
    assert brief.what_happened.startswith("A recent supplier configuration import marked Deccan Brake Systems")
    assert brief.customer_confirmed_unintended is True
    warehouses = {warehouse.warehouse_name: warehouse for warehouse in brief.warehouses}
    assert warehouses["Bengaluru DC"].reported_by_customer is True
    assert "70 units" in warehouses["Bengaluru DC"].outcome
    assert warehouses["Pune DC"].reported_by_customer is False
    assert warehouses["Pune DC"].outcome.startswith("Affected as well")

    brief_text = brief.model_dump_json()
    for internal in ["NO_ELIGIBLE_SUPPLIER", "ReplenishmentService", "INC-", "run_id", "evidence", "Nova", "Prime"]:
        assert internal not in brief_text


@pytest.mark.parametrize(
    ("bad_text", "expected_problem"),
    [
        ("We saw the same at Nova Trucks.", "Mentions another customer (Nova Trucks)"),
        ("Tracked as INC-1001.", "Contains an incident number"),
        ("See evidence 4 for details.", "Contains an evidence ID"),
        ("The log said NO_ELIGIBLE_SUPPLIER.", "Contains the internal term NO_ELIGIBLE_SUPPLIER"),
        ("ReplenishmentService skipped it.", "Contains the internal term ReplenishmentService"),
        ("It is fixed \N{EM DASH} thank you.", "Contains an em dash or en dash"),
        ("It is fixed \N{EN DASH} thank you.", "Contains an em dash or en dash"),
    ],
)
def test_the_reply_check_catches_internal_details(resolved, bad_text, expected_problem):
    body = GOOD_REPLY.replace("Thank you for confirming", f"{bad_text} Thank you for confirming")
    with Session(resolved.engine) as session:
        incident = load_incident(session)
        problems = check_reply(session, incident, build_customer_brief(session, incident), body, resolved.log_file)
    assert expected_problem in problems


def test_the_reply_check_catches_a_run_id(resolved):
    run_id = resolved.timeline.failed_run_id
    body = GOOD_REPLY.replace("Thank you", f"Run {run_id} showed it. Thank you")
    with Session(resolved.engine) as session:
        incident = load_incident(session)
        problems = check_reply(session, incident, build_customer_brief(session, incident), body, resolved.log_file)
    assert "Contains a run_id" in problems


def test_the_reply_check_needs_every_warehouse_and_the_signature(resolved):
    body = GOOD_REPLY.replace("Pune DC", "the other warehouse").replace("Syncora Systems Support", "Regards")
    with Session(resolved.engine) as session:
        incident = load_incident(session)
        problems = check_reply(session, incident, build_customer_brief(session, incident), body, resolved.log_file)
    assert "Does not mention Pune DC" in problems
    assert 'Does not end with the signature "Syncora Systems Support"' in problems


class SequenceOfReplies:
    """A fake Communication Agent that answers with a different reply on each call."""

    def __init__(self, replies):
        self.replies = list(replies)
        self.previous_problems = []

    def __call__(self, context, brief, previous_problems=None):
        self.previous_problems.append(previous_problems)
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return CustomerReply(body=reply)


def approve_with_replies(incident, monkeypatch, replies) -> SequenceOfReplies:
    fake_agent = SequenceOfReplies(replies)
    monkeypatch.setattr(resolution_workflow.communication_agent, "run_communication_agent", fake_agent)
    investigate_ticket(incident.engine, "TKT-1001", log_file=incident.log_file)
    approve(incident)
    return fake_agent


def test_a_bad_first_reply_is_retried_with_the_problems(incident, fake_agents, monkeypatch):
    fake_agent = approve_with_replies(incident, monkeypatch, [GOOD_REPLY.replace("Pune DC", "Pune"), GOOD_REPLY])

    assert fake_agent.previous_problems == [None, ["Does not mention Pune DC"]]
    with Session(incident.engine) as session:
        assert load_incident(session).status == IncidentStatus.RESOLVED


def test_two_bad_replies_hand_the_incident_to_a_human(incident, fake_agents, monkeypatch):
    bad_reply = GOOD_REPLY + "\nINC-1001"
    approve_with_replies(incident, monkeypatch, [bad_reply, bad_reply])

    with Session(incident.engine) as session:
        incident_row = load_incident(session)
        assert incident_row.status == IncidentStatus.NEEDS_MANUAL_ACTION
        assert incident_row.customer_reply is None
        assert session.get(SupportTicket, "TKT-1001").status == TicketStatus.IN_PROGRESS
        [communication] = evidence_rows(session, "communication_agent")
        assert evidence_rows(session, "incident_indexing") == []
    assert communication.summary.startswith("No reply sent, a human must write it")
    assert len(communication.details["attempts"]) == 2
    assert fake_agents["index"].upserts == []


def test_a_failing_agent_also_hands_the_incident_to_a_human(incident, fake_agents, monkeypatch):
    approve_with_replies(incident, monkeypatch, [MaxTurnsExceeded("x"), MaxTurnsExceeded("x")])
    with Session(incident.engine) as session:
        assert load_incident(session).status == IncidentStatus.NEEDS_MANUAL_ACTION


def test_the_resolved_incident_is_indexed_with_the_customer_only_in_metadata(resolved, fake_agents):
    [(namespace, [vector])] = fake_agents["index"].upserts

    assert namespace == "resolved_incidents"
    assert vector["id"].startswith("INC-1001-") and vector["id"].endswith("Z")
    metadata = vector["metadata"]
    assert (metadata["customer_id"], metadata["incident_number"], metadata["doc_type"]) == (
        101,
        "INC-1001",
        "past_incident",
    )
    document = metadata["text"]
    assert "Root cause type: configuration_change" in document
    assert "NO_ELIGIBLE_SUPPLIER" in document
    for identifying in ["Atlas", "BRK-102", "Deccan", "Bengaluru", "Pune", "8001", "501"]:
        assert identifying not in document


def test_two_resolutions_of_the_same_incident_number_get_two_vectors(resolved, fake_agents):
    with Session(resolved.engine, expire_on_commit=False) as session:
        incident = load_incident(session)
        # A later run after a reset reuses INC-1001 but resolves at a different time.
        incident.resolved_at = incident.resolved_at + timedelta(hours=3)
        index_resolved_incident(session, incident)

    stored = fake_agents["index"].vectors_by_namespace["resolved_incidents"]
    assert len(stored) == 2
    assert {vector["metadata"]["incident_number"] for vector in stored.values()} == {"INC-1001"}


def test_an_indexing_failure_keeps_the_incident_resolved_and_can_be_retried(incident, fake_agents, monkeypatch):
    def unreachable_pinecone():
        raise resolution_workflow.ConfigError("PINECONE_API_KEY is not set")

    monkeypatch.setattr(resolution_workflow, "get_knowledge_index", unreachable_pinecone)
    investigate_ticket(incident.engine, "TKT-1001", log_file=incident.log_file)
    outcome = approve(incident)

    assert outcome.final_status == IncidentStatus.RESOLVED
    assert outcome.resolution.indexing.startswith("failed: ConfigError")

    monkeypatch.setattr(resolution_workflow, "get_knowledge_index", lambda: fake_agents["index"])
    retried = resolve_incident(incident.engine, "INC-1001", log_file=incident.log_file)
    assert retried.indexing.startswith("indexed as INC-1001-")
    again = resolve_incident(incident.engine, "INC-1001", log_file=incident.log_file)
    assert again.indexing.startswith("already indexed as")
    assert len(fake_agents["index"].upserts) == 1


def test_only_a_validated_incident_can_be_resolved(incident, fake_agents):
    investigate_ticket(incident.engine, "TKT-1001", log_file=incident.log_file)
    with pytest.raises(ResolutionError, match="only a REMEDIATING incident is resolved"):
        resolve_incident(incident.engine, "INC-1001", log_file=incident.log_file)


def test_the_incident_document_is_built_from_structured_fields(resolved):
    with Session(resolved.engine) as session:
        document = build_incident_document(session, load_incident(session))
    assert "2 warehouses affected, 1 reported by the customer" in document
    assert "after the customer confirmed the change was unintended" in document
    assert "Validation: passed at 2 of 2 locations." in document
