"""After a validated fix: write the customer reply, resolve the incident, and index it so future cases can learn.

Everything that decides what the customer sees, and what gets indexed, is plain Python built from a whitelist.
"""

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import get_args
from zoneinfo import ZoneInfo

from openai import OpenAIError
from pinecone.exceptions import PineconeException
from sqlalchemy import Engine
from sqlmodel import Session, select

from app.config import ConfigError
from app.knowledge_store import (
    RESOLVED_INCIDENTS_NAMESPACE,
    VectorCountTimeoutError,
    compact_utc,
    embed_texts,
    get_knowledge_index,
    make_incident_uid,
    wait_until_vector_exists,
)
from app.logging_setup import LOG_FILE
from app.models.business import Customer, Product, Supplier, Warehouse
from app.models.common import utc_now
from app.models.configuration import ChangeSource, ConfigurationChange, CustomerSettings
from app.models.support import (
    ActionType,
    ApprovalStatus,
    ExecutionStatus,
    Incident,
    IncidentAction,
    IncidentEvidence,
    IncidentStatus,
    ServiceName,
    SupportTicket,
    TicketStatus,
)
from app.services.replenishment_service import ReplenishmentCode, run_replenishment
from support_agents import communication_agent
from support_agents.common import AGENT_ERRORS, InvestigationContext
from support_agents.communication_agent import CustomerBrief, WarehouseOutcome
from tools.log_tools import read_customer_entries
from tools.remediation_tools import find_deactivating_change
from workflow.recovery import record_interrupted_remediation, undo_unexecuted_approval
from workflow.validation import ValidationResult, record_validation, validate_fix

SIGNATURE = "Syncora Systems Support"
INDEXING_ERRORS = (ConfigError, OpenAIError, PineconeException, VectorCountTimeoutError)


class ResolutionError(Exception):
    """The incident is not in a state where a reply can be written. Nothing has been changed."""


@dataclass
class ResolutionOutcome:
    incident_number: str
    final_status: IncidentStatus
    reply: str | None = None
    reply_problems: list[str] = field(default_factory=list)
    indexing: str | None = None
    validation: ValidationResult | None = None
    note: str | None = None


def resolve_incident(engine: Engine, incident_number: str, log_file: Path = LOG_FILE) -> ResolutionOutcome:
    """Finish a remediated incident: validate if needed, reply, resolve and index.

    Also the recovery path after an interrupted run. A fix that was approved but never ran goes back to waiting for
    a decision; a fix that ran without a recorded validation is validated now; a RESOLVED incident whose indexing
    failed is indexed again.
    """
    with Session(engine, expire_on_commit=False) as session:
        incident = session.exec(select(Incident).where(Incident.incident_number == incident_number)).one_or_none()
        if incident is None:
            raise ResolutionError(f"Incident {incident_number} not found")
        if incident.status == IncidentStatus.RESOLVED:
            return ResolutionOutcome(incident_number, incident.status, indexing=retry_indexing(session, incident))
        if incident.status != IncidentStatus.REMEDIATING:
            raise ResolutionError(
                f"{incident.incident_number} is {incident.status}; only a REMEDIATING incident is resolved"
            )

        try:
            return finish_remediated_incident(session, engine, incident, log_file)
        except ResolutionError:
            raise
        except BaseException as interruption:
            # The fix already ran, so the incident stays REMEDIATING and this same function can finish it later.
            record_interrupted_remediation(session, incident, interruption)
            raise


def finish_remediated_incident(
    session: Session, engine: Engine, incident: Incident, log_file: Path
) -> ResolutionOutcome:
    action = executed_fix(session, incident)
    if action.approval_status == ApprovalStatus.APPROVED and action.execution_status == ExecutionStatus.NOT_STARTED:
        undo_unexecuted_approval(session, incident, action, "never got to run because the run was stopped")
        return ResolutionOutcome(
            incident.incident_number,
            incident.status,
            note="The fix was approved but never ran. Nothing was changed; it is waiting for a decision again.",
        )

    validation = None
    if latest_evidence(session, incident, "validation") is None:
        validation = validate_with_a_fresh_run(session, incident, log_file)
        if not validation.passed:
            return ResolutionOutcome(incident.incident_number, incident.status, validation=validation)

    context = InvestigationContext(customer_id=incident.customer_id, engine=engine, log_file=log_file)
    try:
        brief = build_customer_brief(session, incident)
    except ResolutionError as error:
        return hand_to_human(session, incident, None, [str(error)], [])

    reply, attempts = write_customer_reply(session, incident, brief, context)
    if reply is None:
        return hand_to_human(session, incident, brief, attempts[-1]["problems"], attempts)

    details = reply_details(brief, attempts)
    save_evidence(session, incident, "communication_agent", "Customer reply accepted", details)
    mark_resolved(session, incident, reply)
    indexing = index_resolved_incident(session, incident)
    return ResolutionOutcome(
        incident.incident_number, incident.status, reply=reply, indexing=indexing, validation=validation
    )


def validate_with_a_fresh_run(session: Session, incident: Incident, log_file: Path) -> ValidationResult:
    """The fix ran but its validation was never recorded. A new replenishment run is safe (it replaces GENERATED
    rows), so validate that run instead of trying to recover the interrupted one."""
    run_summary = run_replenishment(session, incident.customer_id)
    session.commit()
    validation = validate_fix(session, incident, run_summary.run_id, log_file)
    record_validation(session, incident, validation)
    return validation


def latest_evidence(session: Session, incident: Incident, source: str) -> IncidentEvidence | None:
    statement = (
        select(IncidentEvidence)
        .where(IncidentEvidence.incident_id == incident.incident_id, IncidentEvidence.source == source)
        .order_by(IncidentEvidence.evidence_id.desc())
    )
    return session.exec(statement).first()


def save_evidence(session: Session, incident: Incident, source: str, summary: str, details: dict) -> None:
    session.add(IncidentEvidence(incident_id=incident.incident_id, source=source, summary=summary, details=details))
    session.commit()


def executed_fix(session: Session, incident: Incident) -> IncidentAction:
    statement = select(IncidentAction).where(
        IncidentAction.incident_id == incident.incident_id, IncidentAction.action_type == ActionType.REMEDIATION
    )
    return session.exec(statement.order_by(IncidentAction.action_id.desc())).first()


def build_customer_brief(session: Session, incident: Incident) -> CustomerBrief:
    """The only information the Communication Agent gets, written from fixed templates."""
    action = executed_fix(session, incident)
    if action is None or action.parameters.get("action") != "reactivate_supplier_mapping":
        raise ResolutionError("No reply template exists for this kind of fix, so a human must write the reply")

    ticket = session.get(SupportTicket, incident.ticket_id)
    part_number = session.get(Product, action.parameters["product_id"]).part_number
    supplier_name = session.get(Supplier, action.parameters["supplier_id"]).supplier_name
    timezone_name = session.get(CustomerSettings, incident.customer_id).timezone
    fixed_on = action.executed_at.astimezone(ZoneInfo(timezone_name))

    return CustomerBrief(
        customer_name=session.get(Customer, incident.customer_id).customer_name,
        ticket_subject=ticket.subject,
        ticket_description=ticket.description,
        part_number=part_number,
        what_happened=describe_cause(session, incident, action, supplier_name, part_number),
        action_taken=(
            f"We reactivated {supplier_name} as a supplier for {part_number} and reran replenishment planning."
        ),
        customer_confirmed_unintended=bool(action.customer_confirmed),
        fixed_on=f"{fixed_on.day} {fixed_on:%B %Y}",
        warehouses=describe_warehouses(session, incident),
    )


def find_breaking_change(session: Session, incident: Incident, action: IncidentAction) -> ConfigurationChange | None:
    return find_deactivating_change(session, incident.customer_id, action.parameters["product_supplier_id"])


def describe_cause(
    session: Session, incident: Incident, action: IncidentAction, supplier_name: str, part_number: str
) -> str:
    change = find_breaking_change(session, incident, action)
    if change is not None and change.change_source == ChangeSource.IMPORT:
        how = "A recent supplier configuration import marked"
    elif change is not None and change.change_source == ChangeSource.USER:
        how = "A recent change to the supplier settings marked"
    else:
        how = "A recent change marked"
    return (
        f"{how} {supplier_name} as inactive for {part_number}. Without an active supplier, replenishment planning "
        f"could not create a recommendation for this part."
    )


def describe_warehouses(session: Session, incident: Incident) -> list[WarehouseOutcome]:
    rca_locations = latest_evidence(session, incident, "rca_agent").details["affected_locations"]
    reported = {location["warehouse_id"]: location["reported_by_customer"] for location in rca_locations}
    outcomes = []
    for check in latest_evidence(session, incident, "validation").details["checks"]:
        if check["expected_qty"] and check["expected_qty"] > 0:
            outcome = f"Replenishment now recommends ordering {check['found_qty']} units again."
        else:
            outcome = (
                "Stock currently covers expected demand, so no order is needed right now. "
                "The part is eligible for replenishment again."
            )
        if not reported.get(check["warehouse_id"], False):
            outcome = f"Affected as well, but had not shown symptoms yet because stock was sufficient. {outcome}"
        outcomes.append(
            WarehouseOutcome(
                warehouse_name=session.get(Warehouse, check["warehouse_id"]).warehouse_name,
                reported_by_customer=reported.get(check["warehouse_id"], False),
                outcome=outcome,
            )
        )
    return outcomes


def write_customer_reply(
    session: Session, incident: Incident, brief: CustomerBrief, context: InvestigationContext
) -> tuple[str | None, list[dict]]:
    """Ask the agent for a reply and check it. One retry with the problems listed. Returns None if both fail."""
    attempts = []
    previous_problems = None
    for attempt_number in (1, 2):
        try:
            body = communication_agent.run_communication_agent(context, brief, previous_problems).body
            problems = check_reply(session, incident, brief, body, context.log_file)
        except AGENT_ERRORS as error:
            body, problems = None, [f"The agent failed: {type(error).__name__}"]
        attempts.append({"attempt": attempt_number, "reply": body, "problems": problems})
        if not problems:
            return body, attempts
        previous_problems = problems
    return None, attempts


def check_reply(session: Session, incident: Incident, brief: CustomerBrief, body: str, log_file: Path) -> list[str]:
    """Everything the reply must not contain, and everything it must. Plain Python, so it is always enforced."""
    problems = []
    for other in session.exec(select(Customer).where(Customer.customer_id != incident.customer_id)).all():
        if other.customer_name.lower() in body.lower() or re.search(rf"\b{re.escape(other.customer_code)}\b", body):
            problems.append(f"Mentions another customer ({other.customer_name})")
    if re.search(r"\bINC-\d+", body):
        problems.append("Contains an incident number")
    run_ids = {entry.run_id for entry in read_customer_entries(incident.customer_id, log_file) if entry.run_id}
    if any(run_id in body for run_id in run_ids):
        problems.append("Contains a run_id")
    if re.search(r"\bevidence[\s_#-]*(id)?[\s#:]*\d+", body, re.IGNORECASE):
        problems.append("Contains an evidence ID")
    for internal_term in [code.value for code in ReplenishmentCode] + list(get_args(ServiceName)):
        if internal_term in body:
            problems.append(f"Contains the internal term {internal_term}")
    if "\N{EM DASH}" in body or "\N{EN DASH}" in body:
        problems.append("Contains an em dash or en dash")
    lines = [line.strip() for line in body.strip().splitlines() if line.strip()]
    if not lines or lines[-1] != SIGNATURE:
        problems.append(f'Does not end with the signature "{SIGNATURE}"')
    for warehouse in brief.warehouses:
        if warehouse.warehouse_name not in body:
            problems.append(f"Does not mention {warehouse.warehouse_name}")
    return problems


def reply_details(brief: CustomerBrief | None, attempts: list[dict]) -> dict:
    return {"brief": brief.model_dump(mode="json") if brief else None, "attempts": attempts}


def hand_to_human(
    session: Session, incident: Incident, brief: CustomerBrief | None, problems: list[str], attempts: list[dict]
) -> ResolutionOutcome:
    summary = f"No reply sent, a human must write it: {'; '.join(problems)}"
    save_evidence(session, incident, "communication_agent", summary, reply_details(brief, attempts))
    incident.status = IncidentStatus.NEEDS_MANUAL_ACTION
    session.commit()
    return ResolutionOutcome(incident.incident_number, incident.status, reply_problems=problems)


def mark_resolved(session: Session, incident: Incident, reply: str) -> None:
    incident.customer_reply = reply
    incident.status = IncidentStatus.RESOLVED
    incident.resolved_at = utc_now()
    session.get(SupportTicket, incident.ticket_id).status = TicketStatus.RESOLVED
    session.commit()


def build_incident_document(session: Session, incident: Incident) -> str:
    """The text indexed for future investigations. Generic wording only: it never names the customer, the part,
    the supplier or a warehouse, because those would identify the customer."""
    rca = latest_evidence(session, incident, "rca_agent").details
    log_findings = latest_evidence(session, incident, "log_agent")
    symptom_codes = ", ".join(log_findings.details["symptom_codes"]) if log_findings else "unknown"
    validation = latest_evidence(session, incident, "validation").details
    action = executed_fix(session, incident)
    change = find_breaking_change(session, incident, action)

    location_count = len(rca["affected_locations"])
    reported_count = sum(location["reported_by_customer"] for location in rca["affected_locations"])
    passed_count = sum(check["passed"] for check in validation["checks"])
    change_kind = {ChangeSource.IMPORT: "supplier configuration import", ChangeSource.USER: "user change"}.get(
        change.change_source if change else None, "configuration change"
    )
    confirmation = ", after the customer confirmed the change was unintended" if action.customer_confirmed else ""
    return (
        f"Resolved incident {incident.incident_number} ({incident.resolved_at:%Y-%m-%d})\n"
        f"Symptom: a part disappeared from replenishment recommendations ({symptom_codes}); "
        f"{location_count} warehouses affected, {reported_count} reported by the customer.\n"
        f"Root cause type: {rca['root_cause_type']}\n"
        f"Cause: a customer {change_kind} set the part's supplier mapping to inactive, leaving it with no "
        f"active supplier.\n"
        f"Fix: {action.parameters['action']}{confirmation}.\n"
        f"Validation: passed at {passed_count} of {len(validation['checks'])} locations."
    )


def index_resolved_incident(session: Session, incident: Incident) -> str:
    """Add the resolved incident to Pinecone. A failure is recorded and the incident stays RESOLVED."""
    # One vector per resolution: incident numbers repeat after a reset, so the resolution time keeps IDs unique.
    vector_id = f"{incident.incident_number}-{compact_utc(incident.resolved_at)}"
    try:
        document = build_incident_document(session, incident)
        [vector] = embed_texts([document])
        index = get_knowledge_index()
        index.upsert(
            vectors=[{"id": vector_id, "values": vector, "metadata": incident_metadata(incident, vector_id, document)}],
            namespace=RESOLVED_INCIDENTS_NAMESPACE,
            show_progress=False,
        )
        wait_until_vector_exists(index, RESOLVED_INCIDENTS_NAMESPACE, vector_id)
    except INDEXING_ERRORS as error:
        result = f"failed: {type(error).__name__}: {error}"
        save_evidence(session, incident, "incident_indexing", f"Indexing {result}", {"indexed": False})
        return result
    save_evidence(
        session, incident, "incident_indexing", f"Indexed as {vector_id}", {"indexed": True, "vector_id": vector_id}
    )
    return f"indexed as {vector_id}"


def incident_metadata(incident: Incident, vector_id: str, document: str) -> dict:
    # The customer is only in metadata, so search can tell same-customer incidents apart without naming anyone.
    return {
        "doc_type": "past_incident",
        "source": f"{RESOLVED_INCIDENTS_NAMESPACE}/{vector_id}",
        "title": f"Resolved incident {incident.incident_number}",
        "section": "Summary",
        "text": document,
        "incident_number": incident.incident_number,
        "incident_uid": make_incident_uid(incident.incident_number, incident.created_at),
        "customer_id": incident.customer_id,
        "resolved_at": incident.resolved_at.isoformat(),
    }


def retry_indexing(session: Session, incident: Incident) -> str:
    last_attempt = latest_evidence(session, incident, "incident_indexing")
    if last_attempt is not None and last_attempt.details.get("indexed"):
        return f"already {last_attempt.summary[0].lower()}{last_attempt.summary[1:]}"
    return index_resolved_incident(session, incident)
