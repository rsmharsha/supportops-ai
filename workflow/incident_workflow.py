"""The orchestrator: runs the investigation agents for one ticket and records everything they find.

Plain Python decides which agent runs and what it gets. Agents never call each other.
"""

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import NoReturn

from pydantic import BaseModel
from sqlalchemy import Engine, func
from sqlmodel import Session, select

from app.knowledge_store import make_incident_uid
from app.logging_setup import LOG_FILE
from app.models.support import (
    ActionType,
    ApprovalStatus,
    Incident,
    IncidentAction,
    IncidentEvidence,
    IncidentStatus,
    SupportTicket,
    TicketStatus,
)
from support_agents import (
    configuration_agent,
    database_agent,
    deployment_agent,
    knowledge_agent,
    log_agent,
    rca_agent,
    remediation_agent,
    triage_agent,
)
from support_agents.common import AGENT_ERRORS, InvestigationContext, get_customer_timezone
from support_agents.configuration_agent import ConfigurationFindings
from support_agents.database_agent import DatabaseFindings
from support_agents.deployment_agent import DeploymentFindings
from support_agents.knowledge_agent import KnowledgeFindings
from support_agents.log_agent import LogFindings
from support_agents.rca_agent import AffectedLocation, RcaResult
from support_agents.remediation_agent import RemediationProposal
from support_agents.triage_agent import TriageResult, build_case_brief
from tools.common import ToolError
from tools.log_tools import WarehouseLogStatus, summarize_product_skips
from tools.remediation_tools import CUSTOMER_CHANGE_SOURCES, find_deactivating_change, find_supplier_mapping
from workflow.validation import build_verification_plan

ACTIVE_STATUSES = [
    IncidentStatus.INVESTIGATING,
    IncidentStatus.AWAITING_APPROVAL,
    IncidentStatus.REMEDIATING,
    IncidentStatus.NEEDS_MANUAL_ACTION,
]


class InvestigationError(Exception):
    """Base class for reasons an investigation cannot start or finish."""


class TicketNotFoundError(InvestigationError):
    pass


class ActiveIncidentError(InvestigationError):
    pass


class InvestigationFailedError(InvestigationError):
    """Triage, the RCA or the remediation proposal failed. The incident is kept as INVESTIGATION_FAILED."""


@dataclass
class IncidentState:
    ticket: SupportTicket
    incident: Incident
    triage: TriageResult | None = None
    log_findings: LogFindings | None = None
    product_skips: list[WarehouseLogStatus] | None = None
    database_findings: DatabaseFindings | None = None
    configuration_findings: ConfigurationFindings | None = None
    deployment_findings: DeploymentFindings | None = None
    knowledge_findings: KnowledgeFindings | None = None
    rca: RcaResult | None = None
    failed_steps: list[str] = field(default_factory=list)
    locations_added_by_check: list[AffectedLocation] = field(default_factory=list)
    rca_warnings: list[str] = field(default_factory=list)
    remediation: RemediationProposal | None = None
    remediation_action: IncidentAction | None = None


def investigate_ticket(
    engine: Engine,
    ticket_id: str,
    log_file: Path = LOG_FILE,
    report_progress: Callable[[str], None] = lambda message: None,
) -> IncidentState:
    """Investigate a ticket and propose a fix.

    The incident ends as AWAITING_APPROVAL, NEEDS_MANUAL_ACTION or, if a key step failed, INVESTIGATION_FAILED.
    """
    # expire_on_commit=False keeps the ticket and incident readable after each commit and after the session closes.
    with Session(engine, expire_on_commit=False) as session:
        ticket = session.get(SupportTicket, ticket_id)
        if ticket is None:
            raise TicketNotFoundError(f"Ticket {ticket_id} not found")
        ensure_no_active_incident(session, ticket_id)

        state = IncidentState(ticket=ticket, incident=open_incident(session, ticket))
        try:
            report_progress(f"Opened {state.incident.incident_number} for {ticket_id}")
            context = InvestigationContext(
                customer_id=ticket.customer_id,
                engine=engine,
                log_file=log_file,
                incident_uid=make_incident_uid(state.incident.incident_number, state.incident.created_at),
            )
            timezone_name = get_customer_timezone(engine, ticket.customer_id)

            run_triage_step(session, state, context, report_progress)
            run_investigation_steps(session, state, context, report_progress)
            run_knowledge_step(session, state, context, report_progress)
            run_rca_step(session, state, context, timezone_name, report_progress)
            run_remediation_step(session, state, context, timezone_name, report_progress)
        except InvestigationError:
            raise
        except BaseException as interruption:
            # A Streamlit stop or Ctrl+C is a BaseException, so the agent error handling never sees it. Without this
            # the incident would stay INVESTIGATING forever and block the ticket from being investigated again.
            record_interrupted_investigation(session, state, interruption)
            raise
        return state


def record_interrupted_investigation(session: Session, state: IncidentState, interruption: BaseException) -> None:
    session.rollback()
    if state.incident.status != IncidentStatus.INVESTIGATING:
        return
    summary = f"INTERRUPTED: the investigation stopped before it finished ({type(interruption).__name__})"
    save_evidence(session, state.incident, "workflow", summary, {"interrupted": True})
    state.incident.status = IncidentStatus.INVESTIGATION_FAILED
    state.ticket.status = TicketStatus.OPEN
    session.commit()


def ensure_no_active_incident(session: Session, ticket_id: str) -> None:
    statement = select(Incident).where(Incident.ticket_id == ticket_id, Incident.status.in_(ACTIVE_STATUSES))
    active_incident = session.exec(statement).first()
    if active_incident is not None:
        raise ActiveIncidentError(
            f"Ticket {ticket_id} already has {active_incident.incident_number} with status {active_incident.status}"
        )


def open_incident(session: Session, ticket: SupportTicket) -> Incident:
    # Setting the ID ourselves lets the number follow it, so the first incident after a reset is INC-1001.
    next_incident_id = (session.exec(select(func.max(Incident.incident_id))).one() or 0) + 1
    incident = Incident(
        incident_id=next_incident_id,
        incident_number=f"INC-{1000 + next_incident_id}",
        ticket_id=ticket.ticket_id,
        customer_id=ticket.customer_id,
        status=IncidentStatus.INVESTIGATING,
    )
    ticket.status = TicketStatus.IN_PROGRESS
    session.add(incident)
    session.commit()
    return incident


def save_evidence(
    session: Session, incident: Incident, source: str, summary: str, details: dict, raw_excerpt: str | None = None
) -> IncidentEvidence:
    evidence = IncidentEvidence(
        incident_id=incident.incident_id, source=source, summary=summary, details=details, raw_excerpt=raw_excerpt
    )
    session.add(evidence)
    session.commit()
    return evidence


def save_failure(session: Session, state: IncidentState, source: str, error: Exception) -> None:
    state.failed_steps.append(source)
    save_evidence(session, state.incident, source, f"FAILED: {type(error).__name__}: {error}", {"failed": True})


def mark_investigation_failed(session: Session, state: IncidentState, failed_step: str, error: Exception) -> NoReturn:
    save_failure(session, state, failed_step, error)
    state.incident.status = IncidentStatus.INVESTIGATION_FAILED
    # The ticket goes back to OPEN so it can be investigated again.
    state.ticket.status = TicketStatus.OPEN
    session.commit()
    raise InvestigationFailedError(
        f"{state.incident.incident_number}: {failed_step} failed ({type(error).__name__}). Incident kept as a record."
    ) from error


def run_triage_step(
    session: Session, state: IncidentState, context: InvestigationContext, report_progress: Callable[[str], None]
) -> None:
    report_progress("triage_agent")
    try:
        triage = triage_agent.run_triage(context, state.ticket)
    except AGENT_ERRORS as error:
        mark_investigation_failed(session, state, "triage_agent", error)
    state.triage = triage
    state.incident.category = triage.category
    state.incident.severity = triage.severity
    state.incident.affected_service = triage.affected_service
    save_evidence(session, state.incident, "triage_agent", triage.summary, triage.model_dump(mode="json"))


def run_agent_step(
    session: Session,
    state: IncidentState,
    source: str,
    run_agent_now: Callable[[], BaseModel],
    report_progress: Callable[[str], None],
) -> BaseModel | None:
    """Run one investigation agent and save its findings. A failure is recorded and the investigation carries on."""
    report_progress(source)
    try:
        findings = run_agent_now()
    except AGENT_ERRORS as error:
        save_failure(session, state, source, error)
        return None
    raw_excerpt = "\n".join(findings.evidence_lines) if isinstance(findings, LogFindings) else None
    save_evidence(session, state.incident, source, findings.summary, findings.model_dump(mode="json"), raw_excerpt)
    return findings


def run_investigation_steps(
    session: Session, state: IncidentState, context: InvestigationContext, report_progress: Callable[[str], None]
) -> None:
    ticket, triage = state.ticket, state.triage
    if "logs" in triage.investigations:
        state.log_findings = run_agent_step(
            session, state, "log_agent", lambda: log_agent.run_log_agent(context, ticket, triage), report_progress
        )
        save_product_skips(session, state, context)
    if "database" in triage.investigations:
        state.database_findings = run_agent_step(
            session,
            state,
            "database_agent",
            lambda: database_agent.run_database_agent(context, ticket, triage),
            report_progress,
        )
    if "configuration" in triage.investigations:
        state.configuration_findings = run_agent_step(
            session,
            state,
            "configuration_agent",
            lambda: configuration_agent.run_configuration_agent(context, ticket, triage),
            report_progress,
        )
    if should_check_deployments(state):
        state.deployment_findings = run_agent_step(
            session,
            state,
            "deployment_agent",
            lambda: deployment_agent.run_deployment_agent(context, ticket, triage),
            report_progress,
        )


def save_product_skips(session: Session, state: IncidentState, context: InvestigationContext) -> None:
    """Store the computed per-warehouse status next to the Log Agent's findings, so the RCA always has the full list."""
    product_id = state.triage.product_id
    if product_id is None:
        return
    state.product_skips = summarize_product_skips(context.customer_id, product_id, log_file=context.log_file)
    skipped = [str(status.warehouse_id) for status in state.product_skips if status.currently_skipped]
    summary = f"Product {product_id} is currently skipped at warehouses: {', '.join(skipped) or 'none'}"
    warehouses = [status.model_dump(mode="json") for status in state.product_skips]
    details = {"product_id": product_id, "warehouses": warehouses}
    save_evidence(session, state.incident, "log_skip_summary", summary, details)


def should_check_deployments(state: IncidentState) -> bool:
    # Triage may ask for it directly; otherwise a product that used to work means something changed recently.
    if state.triage.check_deployments:
        return True
    return state.log_findings is not None and state.log_findings.last_successful_run is not None


def run_knowledge_step(
    session: Session, state: IncidentState, context: InvestigationContext, report_progress: Callable[[str], None]
) -> None:
    earlier_findings = [
        f"{source}: {findings.summary}"
        for source, findings in [
            ("Log", state.log_findings),
            ("Database", state.database_findings),
            ("Configuration", state.configuration_findings),
            ("Deployment", state.deployment_findings),
        ]
        if findings is not None
    ]
    state.knowledge_findings = run_agent_step(
        session,
        state,
        "knowledge_agent",
        lambda: knowledge_agent.run_knowledge_agent(context, state.ticket, state.triage, earlier_findings),
        report_progress,
    )


def run_rca_step(
    session: Session,
    state: IncidentState,
    context: InvestigationContext,
    timezone_name: str,
    report_progress: Callable[[str], None],
) -> None:
    report_progress("rca_agent")
    evidence_rows = list(
        session.exec(
            select(IncidentEvidence)
            .where(IncidentEvidence.incident_id == state.incident.incident_id)
            .order_by(IncidentEvidence.evidence_id)
        ).all()
    )
    case_brief = build_case_brief(state.ticket, state.triage, timezone_name)
    try:
        rca = rca_agent.run_rca_agent(context, case_brief, evidence_rows, state.failed_steps)
    except AGENT_ERRORS as error:
        mark_investigation_failed(session, state, "rca_agent", error)

    state.locations_added_by_check = add_missing_locations(rca, state.product_skips, state.triage)
    state.rca_warnings = drop_unknown_evidence(rca, {row.evidence_id for row in evidence_rows})
    state.rca = rca
    state.incident.root_cause = rca.root_cause
    rca_details = rca.model_dump(mode="json") | {"warnings": state.rca_warnings}
    save_evidence(session, state.incident, "rca_agent", rca.root_cause, rca_details)


def drop_unknown_evidence(rca: RcaResult, incident_evidence_ids: set[int]) -> list[str]:
    """Remove citations of evidence rows that are not part of this incident, so every claim links to real evidence."""
    warnings = [
        f"Dropped citation of evidence_id {item.evidence_id}: not an evidence row of this incident"
        for item in rca.supporting_evidence
        if item.evidence_id not in incident_evidence_ids
    ]
    rca.supporting_evidence = [item for item in rca.supporting_evidence if item.evidence_id in incident_evidence_ids]
    return warnings


def add_missing_locations(
    rca: RcaResult, product_skips: list[WarehouseLogStatus] | None, triage: TriageResult
) -> list[AffectedLocation]:
    """Add every currently skipped warehouse the RCA left out. Plain Python, so the list is always complete."""
    for location in rca.affected_locations:
        location.added_by_check = False
    if not product_skips or triage.product_id is None:
        return []

    listed = {(location.product_id, location.warehouse_id) for location in rca.affected_locations}
    added = [
        AffectedLocation(
            product_id=triage.product_id,
            warehouse_id=status.warehouse_id,
            reported_by_customer=status.warehouse_id == triage.warehouse_id,
            added_by_check=True,
        )
        for status in product_skips
        if status.currently_skipped and (triage.product_id, status.warehouse_id) not in listed
    ]
    rca.affected_locations.extend(added)
    return added


def run_remediation_step(
    session: Session,
    state: IncidentState,
    context: InvestigationContext,
    timezone_name: str,
    report_progress: Callable[[str], None],
) -> None:
    report_progress("remediation_agent")
    case_brief = build_case_brief(state.ticket, state.triage, timezone_name)
    try:
        proposal = remediation_agent.run_remediation_agent(context, case_brief, state.rca, state.configuration_findings)
    except AGENT_ERRORS as error:
        mark_investigation_failed(session, state, "remediation_agent", error)

    state.remediation = proposal
    if proposal.action_type == "no_allowed_action":
        summary = f"No allowed action: {proposal.description}"
        save_evidence(session, state.incident, "remediation_agent", summary, proposal.model_dump(mode="json"))
        state.incident.status = IncidentStatus.NEEDS_MANUAL_ACTION
        session.commit()
        return

    try:
        product_supplier_id = check_proposed_mapping(session, state.ticket.customer_id, proposal)
    except ToolError as error:
        proposal_details = proposal.model_dump(mode="json")
        save_evidence(session, state.incident, "remediation_agent", proposal.description, proposal_details)
        mark_investigation_failed(session, state, "remediation_agent", error)

    customer_changed_it = customer_made_the_change(session, state.ticket.customer_id, product_supplier_id)
    confirmation_forced = enforce_confirmation_rule(proposal, state.rca, customer_changed_it)
    details = proposal.model_dump(mode="json") | {
        "customer_change_in_history": customer_changed_it,
        "confirmation_forced_by_check": confirmation_forced,
    }
    save_evidence(session, state.incident, "remediation_agent", proposal.description, details)
    # The stored plan comes from the same expectations validation will check; the agent's own plan stays in the
    # remediation_agent evidence row.
    affected_locations = [location.model_dump() for location in state.rca.affected_locations]
    verification_plan = build_verification_plan(session, state.ticket.customer_id, affected_locations)
    state.remediation_action = save_remediation_action(
        session, state.incident, proposal, product_supplier_id, verification_plan
    )


def customer_made_the_change(session: Session, customer_id: int, product_supplier_id: int) -> bool:
    """Whether the customer switched the mapping off themselves. Read from the change history, not from an agent."""
    deactivation = find_deactivating_change(session, customer_id, product_supplier_id)
    return deactivation is not None and deactivation.change_source in CUSTOMER_CHANGE_SOURCES


def enforce_confirmation_rule(proposal: RemediationProposal, rca: RcaResult, customer_changed_it: bool) -> bool:
    """A fix that undoes the customer's own change needs their confirmation first, whatever the agents said.

    Returns True when the check had to switch the requirement on.
    """
    needs_confirmation = rca.caused_by_customer_change or customer_changed_it
    if needs_confirmation and not proposal.requires_customer_confirmation:
        proposal.requires_customer_confirmation = True
        proposal.customer_confirmation_question = (
            proposal.customer_confirmation_question
            or "Was the configuration change that deactivated this supplier mapping unintended?"
        )
        return True
    return False


def check_proposed_mapping(session: Session, customer_id: int, proposal: RemediationProposal) -> int:
    """Check the proposed fix is valid for this customer and still needed. Returns the mapping's ID."""
    if proposal.parameters is None:
        raise ToolError("The proposal to reactivate a supplier mapping has no parameters")
    mapping = find_supplier_mapping(
        session, customer_id, proposal.parameters.product_id, proposal.parameters.supplier_id
    )
    if mapping.is_active:
        raise ToolError(
            f"The mapping of supplier {mapping.supplier_id} to product {mapping.product_id} is already active, "
            "so there is nothing to reactivate"
        )
    return mapping.product_supplier_id


def save_remediation_action(
    session: Session,
    incident: Incident,
    proposal: RemediationProposal,
    product_supplier_id: int,
    verification_plan: list[str],
) -> IncidentAction:
    action = IncidentAction(
        incident_id=incident.incident_id,
        action_type=ActionType.REMEDIATION,
        description=proposal.description,
        parameters={
            "action": proposal.action_type,
            "product_id": proposal.parameters.product_id,
            "supplier_id": proposal.parameters.supplier_id,
            "product_supplier_id": product_supplier_id,
        },
        risk_level=proposal.risk_level,
        verification_plan=verification_plan,
        approval_status=ApprovalStatus.PENDING,
        requires_customer_confirmation=proposal.requires_customer_confirmation,
    )
    session.add(action)
    incident.status = IncidentStatus.AWAITING_APPROVAL
    session.commit()
    return action
