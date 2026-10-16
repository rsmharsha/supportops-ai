"""The orchestrator: runs the investigation agents for one ticket and records everything they find.

Plain Python decides which agent runs and what it gets. Agents never call each other.
"""

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import NoReturn

from agents import AgentsException
from openai import OpenAIError
from pydantic import BaseModel
from sqlalchemy import Engine, func
from sqlmodel import Session, select

from app.logging_setup import LOG_FILE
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
from support_agents.common import InvestigationContext, get_customer_timezone
from support_agents.configuration_agent import ConfigurationFindings
from support_agents.database_agent import DatabaseFindings
from support_agents.deployment_agent import DeploymentFindings
from support_agents.knowledge_agent import KnowledgeFindings
from support_agents.log_agent import LogFindings
from support_agents.rca_agent import AffectedLocation, RcaResult
from support_agents.triage_agent import TriageResult, build_case_brief
from tools.log_tools import WarehouseLogStatus, summarize_product_skips

ACTIVE_STATUSES = [IncidentStatus.INVESTIGATING, IncidentStatus.AWAITING_APPROVAL, IncidentStatus.REMEDIATING]
# Errors an agent run can end with. Anything else is a bug in our own code and should not be hidden.
AGENT_ERRORS = (AgentsException, OpenAIError)


class InvestigationError(Exception):
    """Base class for reasons an investigation cannot start or finish."""


class TicketNotFoundError(InvestigationError):
    pass


class ActiveIncidentError(InvestigationError):
    pass


class InvestigationFailedError(InvestigationError):
    """Triage or the RCA failed. The incident is kept with status INVESTIGATION_FAILED."""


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


def investigate_ticket(
    engine: Engine,
    ticket_id: str,
    log_file: Path = LOG_FILE,
    report_progress: Callable[[str], None] = lambda message: None,
) -> IncidentState:
    """Run the full investigation for a ticket and return what was found. The incident ends as INVESTIGATING."""
    # expire_on_commit=False keeps the ticket and incident readable after each commit and after the session closes.
    with Session(engine, expire_on_commit=False) as session:
        ticket = session.get(SupportTicket, ticket_id)
        if ticket is None:
            raise TicketNotFoundError(f"Ticket {ticket_id} not found")
        ensure_no_active_incident(session, ticket_id)

        state = IncidentState(ticket=ticket, incident=open_incident(session, ticket))
        report_progress(f"Opened {state.incident.incident_number} for {ticket_id}")
        context = InvestigationContext(customer_id=ticket.customer_id, engine=engine, log_file=log_file)
        timezone_name = get_customer_timezone(engine, ticket.customer_id)

        run_triage_step(session, state, context, report_progress)
        run_investigation_steps(session, state, context, report_progress)
        run_knowledge_step(session, state, context, report_progress)
        run_rca_step(session, state, context, timezone_name, report_progress)
        return state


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


def mark_investigation_failed(
    session: Session, state: IncidentState, failed_step: str, error: Exception
) -> NoReturn:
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
