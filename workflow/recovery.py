"""Putting an incident back into a state a human can act on after a run was interrupted or hard-killed."""

from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import Engine
from sqlmodel import Session, select

from app.models.common import utc_now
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

# An investigation normally takes one to two minutes; anything this old has died without cleaning up.
STUCK_AFTER = timedelta(minutes=15)


class RecoveryError(Exception):
    """The incident cannot be recovered this way. Nothing has been changed."""


@dataclass
class StuckIncident:
    incident_number: str
    status: IncidentStatus
    minutes_stuck: int
    # "mark_failed" for an investigation, "finish" for a remediation (the fix may already be applied).
    recovery: str


def save_workflow_evidence(session: Session, incident: Incident, summary: str, details: dict) -> None:
    session.add(IncidentEvidence(incident_id=incident.incident_id, source="workflow", summary=summary, details=details))


def undo_unexecuted_approval(session: Session, incident: Incident, action: IncidentAction, reason: str) -> None:
    """The fix never ran, so the approval is withdrawn and the fix waits for a decision again."""
    approver = action.decided_by
    action.approval_status = ApprovalStatus.PENDING
    action.decided_by = None
    action.decided_at = None
    action.decision_note = None
    action.customer_confirmed = None
    action.customer_confirmation_note = None
    incident.status = IncidentStatus.AWAITING_APPROVAL
    summary = (
        f"INTERRUPTED: the approval by {approver} {reason} before the fix ran. Nothing was changed; "
        "the fix is waiting for a decision again."
    )
    save_workflow_evidence(session, incident, summary, {"interrupted": True, "stage": "before_fix"})
    session.commit()


def record_interrupted_remediation(session: Session, incident: Incident, interruption: BaseException) -> None:
    """The fix ran but the rest did not finish. The incident stays REMEDIATING for "Finish incident" to complete."""
    session.rollback()
    summary = (
        f"INTERRUPTED: stopped after the fix was applied ({type(interruption).__name__}). "
        "Use Finish incident to validate and complete it."
    )
    save_workflow_evidence(session, incident, summary, {"interrupted": True, "stage": "after_fix"})
    session.commit()


def find_stuck_incidents(session: Session, now: datetime | None = None) -> list[StuckIncident]:
    """Incidents whose run must have died: investigating, or remediating, for longer than STUCK_AFTER."""
    now = now or utc_now()
    stuck = []
    for incident in session.exec(select(Incident).where(Incident.status == IncidentStatus.INVESTIGATING)).all():
        if now - incident.created_at > STUCK_AFTER:
            minutes = minutes_since(incident.created_at, now)
            stuck.append(StuckIncident(incident.incident_number, incident.status, minutes, "mark_failed"))
    for incident in session.exec(select(Incident).where(Incident.status == IncidentStatus.REMEDIATING)).all():
        # A remediation counts from its approval, since that is when its run started.
        approved_at = latest_remediation_action(session, incident).decided_at
        if approved_at is not None and now - approved_at > STUCK_AFTER:
            minutes = minutes_since(approved_at, now)
            stuck.append(StuckIncident(incident.incident_number, incident.status, minutes, "finish"))
    return stuck


def minutes_since(moment: datetime, now: datetime) -> int:
    return int((now - moment).total_seconds() // 60)


def latest_remediation_action(session: Session, incident: Incident) -> IncidentAction | None:
    statement = select(IncidentAction).where(
        IncidentAction.incident_id == incident.incident_id, IncidentAction.action_type == ActionType.REMEDIATION
    )
    return session.exec(statement.order_by(IncidentAction.action_id.desc())).first()


def mark_stuck_incident_failed(engine: Engine, incident_number: str, now: datetime | None = None) -> None:
    """For a hard kill no handler could catch: free the ticket by marking the dead investigation as failed."""
    now = now or utc_now()
    with Session(engine) as session:
        incident = session.exec(select(Incident).where(Incident.incident_number == incident_number)).one_or_none()
        if incident is None:
            raise RecoveryError(f"Incident {incident_number} not found")
        if incident.status == IncidentStatus.REMEDIATING:
            raise RecoveryError(
                f"{incident_number} is REMEDIATING, so the fix may already be applied. Use Finish incident instead."
            )
        if incident.status != IncidentStatus.INVESTIGATING:
            raise RecoveryError(f"{incident_number} is {incident.status}, not a stuck investigation")
        if now - incident.created_at <= STUCK_AFTER:
            limit_minutes = int(STUCK_AFTER.total_seconds() // 60)
            raise RecoveryError(
                f"{incident_number} started {minutes_since(incident.created_at, now)} minutes ago; it may still be "
                f"running. Only investigations older than {limit_minutes} minutes can be marked."
            )

        summary = (
            f"Marked as failed after {minutes_since(incident.created_at, now)} minutes without finishing; "
            "the run was most likely stopped without a chance to clean up."
        )
        save_workflow_evidence(session, incident, summary, {"marked_stuck": True})
        incident.status = IncidentStatus.INVESTIGATION_FAILED
        session.get(SupportTicket, incident.ticket_id).status = TicketStatus.OPEN
        session.commit()
