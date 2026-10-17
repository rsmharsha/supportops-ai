"""What the dashboard shows, prepared in plain Python. Read-only: nothing here writes to the database.

Kept apart from streamlit_app.py so it can be tested without Streamlit.
"""

from dataclasses import dataclass, field
from datetime import datetime
from zoneinfo import ZoneInfo

from sqlmodel import Session, select

from app.models.business import Customer, Warehouse
from app.models.configuration import CustomerSettings
from app.models.support import ActionType, ApprovalStatus, Incident, IncidentAction, IncidentEvidence, SupportTicket
from workflow.incident_workflow import ACTIVE_STATUSES

SOURCE_LABELS = {
    "triage_agent": "Triage Agent",
    "log_agent": "Log Agent",
    "log_skip_summary": "Log skip summary (computed)",
    "database_agent": "Database Agent",
    "configuration_agent": "Configuration Agent",
    "deployment_agent": "Deployment Agent",
    "knowledge_agent": "Knowledge Agent",
    "rca_agent": "RCA Agent",
    "remediation_agent": "Remediation Agent",
    "validation": "Validation",
    "communication_agent": "Communication Agent",
    "incident_indexing": "Knowledge base indexing",
    "workflow": "Workflow",
}


@dataclass
class TicketRow:
    ticket_id: str
    customer_name: str
    subject: str
    ticket_status: str
    incident_number: str | None
    incident_status: str | None
    can_investigate: bool


@dataclass
class EvidenceGroup:
    source: str
    label: str
    rows: list[IncidentEvidence]


@dataclass
class TimelineEntry:
    time: datetime
    event: str


@dataclass
class LocationRow:
    product_id: int
    warehouse_id: int
    warehouse_name: str
    visibility: str
    added_by_check: bool


@dataclass
class SupportingItem:
    source: str
    finding: str
    evidence: IncidentEvidence | None


@dataclass
class RuledOutDeployment:
    service_name: str
    version: str
    deployed_at_utc: str
    reason: str


@dataclass
class IncidentView:
    incident: Incident
    ticket: SupportTicket
    customer_name: str
    customer_timezone: str
    evidence: list[IncidentEvidence]
    actions: list[IncidentAction]
    warehouse_names: dict[int, str] = field(default_factory=dict)


def source_label(source: str) -> str:
    return SOURCE_LABELS.get(source, source)


def format_utc(moment: datetime | None) -> str:
    return f"{moment:%Y-%m-%d %H:%M:%S} UTC" if moment else "-"


def format_local(moment: datetime, timezone_name: str) -> str:
    return f"{moment.astimezone(ZoneInfo(timezone_name)):%Y-%m-%d %H:%M} {timezone_name}"


def load_ticket_rows(session: Session) -> list[TicketRow]:
    customers = {customer.customer_id: customer.customer_name for customer in session.exec(select(Customer)).all()}
    rows = []
    for ticket in session.exec(select(SupportTicket).order_by(SupportTicket.created_at.desc())).all():
        latest = session.exec(
            select(Incident).where(Incident.ticket_id == ticket.ticket_id).order_by(Incident.incident_id.desc())
        ).first()
        rows.append(
            TicketRow(
                ticket_id=ticket.ticket_id,
                customer_name=customers.get(ticket.customer_id, str(ticket.customer_id)),
                subject=ticket.subject,
                ticket_status=ticket.status,
                incident_number=latest.incident_number if latest else None,
                incident_status=latest.status if latest else None,
                # Same rule the workflow enforces: a ticket with an active incident cannot be investigated again.
                can_investigate=latest is None or latest.status not in ACTIVE_STATUSES,
            )
        )
    return rows


def list_incident_numbers(session: Session) -> list[str]:
    return list(session.exec(select(Incident.incident_number).order_by(Incident.incident_id.desc())).all())


def load_incident_view(session: Session, incident_number: str) -> IncidentView | None:
    incident = session.exec(select(Incident).where(Incident.incident_number == incident_number)).one_or_none()
    if incident is None:
        return None
    evidence = session.exec(
        select(IncidentEvidence)
        .where(IncidentEvidence.incident_id == incident.incident_id)
        .order_by(IncidentEvidence.evidence_id)
    ).all()
    actions = session.exec(
        select(IncidentAction)
        .where(IncidentAction.incident_id == incident.incident_id)
        .order_by(IncidentAction.action_id)
    ).all()
    warehouses = session.exec(select(Warehouse).where(Warehouse.customer_id == incident.customer_id)).all()
    settings = session.get(CustomerSettings, incident.customer_id)
    return IncidentView(
        incident=incident,
        ticket=session.get(SupportTicket, incident.ticket_id),
        customer_name=session.get(Customer, incident.customer_id).customer_name,
        customer_timezone=settings.timezone if settings else "UTC",
        evidence=list(evidence),
        actions=list(actions),
        warehouse_names={warehouse.warehouse_id: warehouse.warehouse_name for warehouse in warehouses},
    )


def latest_details(view: IncidentView, source: str) -> dict | None:
    rows = [row for row in view.evidence if row.source == source]
    return rows[-1].details if rows else None


def remediation_action(view: IncidentView) -> IncidentAction | None:
    fixes = [action for action in view.actions if action.action_type == ActionType.REMEDIATION]
    return fixes[-1] if fixes else None


def group_evidence_by_source(view: IncidentView) -> list[EvidenceGroup]:
    """One group per source, in the order the sources first produced evidence."""
    groups: dict[str, EvidenceGroup] = {}
    for row in view.evidence:
        if row.source not in groups:
            groups[row.source] = EvidenceGroup(row.source, source_label(row.source), [])
        groups[row.source].rows.append(row)
    return list(groups.values())


def build_timeline(view: IncidentView) -> list[TimelineEntry]:
    """Everything that happened to the incident, oldest first, from evidence and action timestamps."""
    entries = [TimelineEntry(view.incident.created_at, f"{view.incident.incident_number} opened")]
    for row in view.evidence:
        entries.append(TimelineEntry(row.created_at, f"{source_label(row.source)}: {shorten(row.summary)}"))
    for action in view.actions:
        if action.action_type == ActionType.REMEDIATION:
            entries.append(TimelineEntry(action.created_at, "Fix proposed, waiting for approval"))
            if action.decided_at is not None:
                verb = "Approved" if action.approval_status == ApprovalStatus.APPROVED else "Rejected"
                entries.append(TimelineEntry(action.decided_at, f"{verb} by {action.decided_by}"))
            if action.executed_at is not None:
                entries.append(TimelineEntry(action.executed_at, f"Fix executed: {shorten(action.execution_result)}"))
    if view.incident.resolved_at is not None:
        entries.append(TimelineEntry(view.incident.resolved_at, "Incident resolved"))
    # sorted() keeps the original order for equal times, so same-second events stay in the order they happened.
    return sorted(entries, key=lambda entry: entry.time)


def shorten(text: str | None, limit: int = 140) -> str:
    if not text:
        return ""
    return text if len(text) <= limit else text[: limit - 3] + "..."


def ruled_out_deployments(view: IncidentView) -> list[RuledOutDeployment]:
    """Taken from the Deployment Agent's structured assessments, not from the RCA's wording."""
    findings = latest_details(view, "deployment_agent")
    if not findings or findings.get("failed"):
        return []
    return [
        RuledOutDeployment(item["service_name"], item["version"], item["deployed_at_utc"], item["reason"])
        for item in findings["deployments"]
        if item["assessment"] == "ruled_out"
    ]


def location_rows(view: IncidentView) -> list[LocationRow]:
    rca = latest_details(view, "rca_agent")
    if not rca or rca.get("failed"):
        return []
    return [
        LocationRow(
            product_id=location["product_id"],
            warehouse_id=location["warehouse_id"],
            warehouse_name=view.warehouse_names.get(location["warehouse_id"], f"Warehouse {location['warehouse_id']}"),
            visibility="reported by customer" if location["reported_by_customer"] else "not yet visible",
            added_by_check=location["added_by_check"],
        )
        for location in rca["affected_locations"]
    ]


def supporting_items(view: IncidentView) -> list[SupportingItem]:
    """Each RCA citation paired with the evidence row it cites."""
    rca = latest_details(view, "rca_agent")
    if not rca or rca.get("failed"):
        return []
    rows_by_id = {row.evidence_id: row for row in view.evidence}
    return [
        SupportingItem(item["source"], item["finding"], rows_by_id.get(item["evidence_id"]))
        for item in rca["supporting_evidence"]
    ]


def confirmation_question(view: IncidentView) -> str | None:
    proposal = latest_details(view, "remediation_agent")
    return proposal.get("customer_confirmation_question") if proposal else None
