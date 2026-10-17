"""What happens after a human decides on a proposed fix: record the decision, apply the fix, and validate it.

Kept apart from the investigation, because approving is a separate run that a person starts.
"""

from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import Engine
from sqlmodel import Session, select

from app.logging_setup import LOG_FILE
from app.models.common import utc_now
from app.models.support import (
    ActionType,
    ApprovalStatus,
    ExecutionStatus,
    Incident,
    IncidentAction,
    IncidentStatus,
    SupportTicket,
    TicketStatus,
)
from app.services.replenishment_service import run_replenishment
from tools.common import ToolError
from tools.remediation_tools import RemediationResult, reactivate_supplier_mapping
from workflow.recovery import record_interrupted_remediation, undo_unexecuted_approval
from workflow.resolution_workflow import ResolutionOutcome, resolve_incident
from workflow.validation import ValidationResult, record_validation, validate_fix


class DecisionError(Exception):
    """The decision cannot be recorded. Nothing has been changed."""


@dataclass
class DecisionOutcome:
    incident_number: str
    approved: bool
    final_status: IncidentStatus
    remediation_result: RemediationResult | None = None
    validation: ValidationResult | None = None
    resolution: ResolutionOutcome | None = None


def decide_action(
    engine: Engine,
    incident_number: str,
    approve: bool,
    decided_by: str,
    decision_note: str,
    customer_confirmed: bool = False,
    customer_confirmation_note: str | None = None,
    log_file: Path = LOG_FILE,
) -> DecisionOutcome:
    """Record a human decision on the pending fix.

    Approving also applies the fix and validates it. A passed validation then writes the customer reply, resolves
    the incident and indexes it.
    """
    with Session(engine, expire_on_commit=False) as session:
        incident = load_incident(session, incident_number)
        action = load_pending_action(session, incident)

        if not approve:
            record_rejection(session, incident, action, decided_by, decision_note)
            return DecisionOutcome(incident_number, approved=False, final_status=incident.status)

        if action.requires_customer_confirmation and not (customer_confirmed and customer_confirmation_note):
            raise DecisionError(
                f"{incident_number}: the fix undoes a change the customer made, so approving needs the customer's "
                "confirmation that the change was unintended. Pass --customer-confirmed and --confirmation-note."
            )
        record_approval(
            session, incident, action, decided_by, decision_note, customer_confirmed, customer_confirmation_note
        )

        try:
            remediation_result, run_id = apply_approved_fix(session, incident, action)
        except ToolError as error:
            record_execution_failure(session, incident, action, str(error))
            return DecisionOutcome(incident_number, approved=True, final_status=incident.status)
        except BaseException as interruption:
            # Stopped (Streamlit rerun, Ctrl+C) while the fix ran. The fix commits in one go, so it either fully ran
            # or did not run at all.
            handle_interrupted_fix(session, incident, action, interruption)
            raise

        try:
            validation = validate_fix(session, incident, run_id, log_file)
            record_validation(session, incident, validation)
        except BaseException as interruption:
            record_interrupted_remediation(session, incident, interruption)
            raise

    resolution = resolve_incident(engine, incident_number, log_file) if validation.passed else None
    return DecisionOutcome(
        incident_number,
        approved=True,
        final_status=resolution.final_status if resolution else incident.status,
        remediation_result=remediation_result,
        validation=validation,
        resolution=resolution,
    )


def handle_interrupted_fix(
    session: Session, incident: Incident, action: IncidentAction, interruption: BaseException
) -> None:
    session.rollback()
    if action.execution_status == ExecutionStatus.NOT_STARTED:
        undo_unexecuted_approval(session, incident, action, f"was interrupted ({type(interruption).__name__})")
    else:
        record_interrupted_remediation(session, incident, interruption)


def load_incident(session: Session, incident_number: str) -> Incident:
    incident = session.exec(select(Incident).where(Incident.incident_number == incident_number)).one_or_none()
    if incident is None:
        raise DecisionError(f"Incident {incident_number} not found")
    return incident


def load_pending_action(session: Session, incident: Incident) -> IncidentAction:
    """The fix waiting for a decision. Anything already decided or executed is refused, so a decision is final."""
    action = session.exec(
        select(IncidentAction)
        .where(IncidentAction.incident_id == incident.incident_id, IncidentAction.action_type == ActionType.REMEDIATION)
        .order_by(IncidentAction.action_id.desc())
    ).first()
    if action is None:
        raise DecisionError(f"{incident.incident_number} has no proposed fix to decide on")
    if action.approval_status != ApprovalStatus.PENDING or action.execution_status != ExecutionStatus.NOT_STARTED:
        raise DecisionError(
            f"{incident.incident_number}: the fix was already decided ({action.approval_status}, "
            f"execution {action.execution_status}). Nothing was changed."
        )
    if incident.status != IncidentStatus.AWAITING_APPROVAL:
        raise DecisionError(f"{incident.incident_number} is {incident.status}, not AWAITING_APPROVAL")
    return action


def record_rejection(
    session: Session, incident: Incident, action: IncidentAction, decided_by: str, decision_note: str
) -> None:
    action.approval_status = ApprovalStatus.REJECTED
    action.decided_by = decided_by
    action.decided_at = utc_now()
    action.decision_note = decision_note
    incident.status = IncidentStatus.REJECTED
    # The customer's problem is still open, so the ticket shows as unresolved again.
    session.get(SupportTicket, incident.ticket_id).status = TicketStatus.OPEN
    session.commit()


def record_approval(
    session: Session,
    incident: Incident,
    action: IncidentAction,
    decided_by: str,
    decision_note: str,
    customer_confirmed: bool,
    customer_confirmation_note: str | None,
) -> None:
    action.approval_status = ApprovalStatus.APPROVED
    action.decided_by = decided_by
    action.decided_at = utc_now()
    action.decision_note = decision_note
    action.customer_confirmed = customer_confirmed if action.requires_customer_confirmation else None
    action.customer_confirmation_note = customer_confirmation_note
    incident.status = IncidentStatus.REMEDIATING
    session.commit()


def apply_approved_fix(session: Session, incident: Incident, action: IncidentAction) -> tuple[RemediationResult, str]:
    """Run the approved fix, then rerun replenishment for the customer. Returns the result and the new run_id."""
    parameters = action.parameters
    if parameters.get("action") != "reactivate_supplier_mapping":
        raise ToolError(f"Unknown action {parameters.get('action')!r}; only reactivate_supplier_mapping can run")

    result = reactivate_supplier_mapping(
        session,
        incident.customer_id,
        parameters["product_id"],
        parameters["supplier_id"],
        approved_by=action.decided_by,
        incident_number=incident.incident_number,
    )
    summary = run_replenishment(session, incident.customer_id)
    action.execution_status = ExecutionStatus.SUCCESS
    action.execution_result = f"{result.message}. Replenishment rerun as run {summary.run_id}."
    action.executed_at = utc_now()
    session.commit()
    return result, summary.run_id


def record_execution_failure(session: Session, incident: Incident, action: IncidentAction, reason: str) -> None:
    # Undo anything the failed fix left half done; the approval itself was already committed.
    session.rollback()
    action.execution_status = ExecutionStatus.FAILED
    action.execution_result = reason
    action.executed_at = utc_now()
    incident.status = IncidentStatus.REOPENED
    session.commit()
