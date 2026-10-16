"""What happens after a human decides on a proposed fix: record the decision, apply the fix, and validate it.

Kept apart from the investigation, because approving is a separate run that a person starts.
"""

from dataclasses import dataclass
from pathlib import Path

from pydantic import BaseModel
from sqlalchemy import Engine
from sqlmodel import Session, select

from app.logging_setup import LOG_FILE
from app.models.business import RecommendationStatus
from app.models.common import utc_now
from app.models.configuration import ReplenishmentRule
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
from app.services.forecast_service import get_forecast, month_start
from app.services.inventory_service import get_inventory
from app.services.replenishment_service import (
    ReplenishmentCode,
    calculate_recommended_qty,
    list_recommendations,
    run_replenishment,
)
from tools.common import ToolError
from tools.log_tools import get_run_log
from tools.remediation_tools import RemediationResult, reactivate_supplier_mapping
from workflow.resolution_workflow import ResolutionOutcome, resolve_incident


class DecisionError(Exception):
    """The decision cannot be recorded. Nothing has been changed."""


class LocationCheck(BaseModel):
    product_id: int
    warehouse_id: int
    expected_qty: int | None
    found_qty: int | None
    log_code: str | None
    passed: bool
    message: str


class ValidationResult(BaseModel):
    passed: bool
    run_id: str
    checks: list[LocationCheck]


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

        validation = validate_fix(session, incident, run_id, log_file)
        record_validation(session, incident, validation)

    resolution = resolve_incident(engine, incident_number, log_file) if validation.passed else None
    return DecisionOutcome(
        incident_number,
        approved=True,
        final_status=resolution.final_status if resolution else incident.status,
        remediation_result=remediation_result,
        validation=validation,
        resolution=resolution,
    )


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


def validate_fix(session: Session, incident: Incident, run_id: str, log_file: Path) -> ValidationResult:
    """Check every affected location against what the replenishment formula says should happen now."""
    checks = [
        check_location(
            session, incident.customer_id, location["product_id"], location["warehouse_id"], run_id, log_file
        )
        for location in load_affected_locations(session, incident)
    ]
    return ValidationResult(passed=bool(checks) and all(check.passed for check in checks), run_id=run_id, checks=checks)


def load_affected_locations(session: Session, incident: Incident) -> list[dict]:
    # The RCA evidence row holds the checked list, including any location added by plain Python.
    rca_row = session.exec(
        select(IncidentEvidence).where(
            IncidentEvidence.incident_id == incident.incident_id, IncidentEvidence.source == "rca_agent"
        )
    ).one()
    return rca_row.details["affected_locations"]


def check_location(
    session: Session, customer_id: int, product_id: int, warehouse_id: int, run_id: str, log_file: Path
) -> LocationCheck:
    log_code = latest_run_code(customer_id, product_id, warehouse_id, run_id, log_file)
    generated = list_recommendations(session, customer_id, product_id, warehouse_id, RecommendationStatus.GENERATED)
    found_qty = generated[0].recommended_qty if len(generated) == 1 else None
    result = {"product_id": product_id, "warehouse_id": warehouse_id, "found_qty": found_qty, "log_code": log_code}

    expected_qty = expected_recommended_qty(session, customer_id, product_id, warehouse_id)
    if expected_qty is None:
        return LocationCheck(**result, expected_qty=None, passed=False, message="Stock, forecast or rule is missing")

    if expected_qty > 0:
        passed = log_code == ReplenishmentCode.RECOMMENDATION_GENERATED and found_qty == expected_qty
        message = f"Expected a recommendation of {expected_qty}; found {found_qty}, log {log_code}"
    else:
        passed = log_code == ReplenishmentCode.NO_REPLENISHMENT_NEEDED and not generated
        message = f"Expected no recommendation (stock covers the target); found {len(generated)}, log {log_code}"
    return LocationCheck(**result, expected_qty=expected_qty, passed=passed, message=message)


def expected_recommended_qty(session: Session, customer_id: int, product_id: int, warehouse_id: int) -> int | None:
    """The quantity replenishment should produce now, from the same formula function the service uses."""
    inventory = get_inventory(session, customer_id, product_id, warehouse_id)
    forecast = get_forecast(session, customer_id, product_id, warehouse_id, month_start(utc_now()))
    rule = session.exec(
        select(ReplenishmentRule).where(
            ReplenishmentRule.customer_id == customer_id,
            ReplenishmentRule.product_id == product_id,
            ReplenishmentRule.warehouse_id == warehouse_id,
        )
    ).one_or_none()
    if inventory is None or forecast is None or rule is None:
        return None
    return calculate_recommended_qty(forecast.forecast_qty, rule.safety_stock_qty, inventory.stock_qty)


def describe_expectation(product_id: int, warehouse_id: int, expected_qty: int | None) -> str:
    """In words, what check_location will require at one location after the fix."""
    location = f"Product {product_id} at warehouse {warehouse_id}"
    if expected_qty is None:
        return f"{location}: cannot be validated, stock, forecast or rule is missing"
    if expected_qty > 0:
        return f"{location}: a GENERATED recommendation of {expected_qty} and RECOMMENDATION_GENERATED in the rerun log"
    return (
        f"{location}: no recommendation, because stock already covers the target, "
        "and NO_REPLENISHMENT_NEEDED in the rerun log"
    )


def build_verification_plan(session: Session, customer_id: int, affected_locations: list[dict]) -> list[str]:
    """The plan stored on the action, computed with the same expectations validation will check."""
    return [
        describe_expectation(
            location["product_id"],
            location["warehouse_id"],
            expected_recommended_qty(session, customer_id, location["product_id"], location["warehouse_id"]),
        )
        for location in affected_locations
    ]


def latest_run_code(customer_id: int, product_id: int, warehouse_id: int, run_id: str, log_file: Path) -> str | None:
    location_lines = [
        entry
        for entry in get_run_log(customer_id, run_id, log_file=log_file)
        if entry.fields.get("product") == str(product_id) and entry.fields.get("warehouse") == str(warehouse_id)
    ]
    return location_lines[-1].code if location_lines else None


def record_validation(session: Session, incident: Incident, validation: ValidationResult) -> None:
    passed_count = sum(check.passed for check in validation.checks)
    verdict = "PASS" if validation.passed else "FAIL"
    location_count = len(validation.checks)
    summary = f"{verdict}: {passed_count} of {location_count} locations as expected after run {validation.run_id}"
    session.add(
        IncidentEvidence(
            incident_id=incident.incident_id,
            source="validation",
            summary=summary,
            details=validation.model_dump(mode="json"),
        )
    )
    session.add(
        IncidentAction(
            incident_id=incident.incident_id,
            action_type=ActionType.VALIDATION,
            description="Check every affected location after the fix",
            parameters={"run_id": validation.run_id},
            approval_status=ApprovalStatus.NOT_REQUIRED,
            execution_status=ExecutionStatus.SUCCESS if validation.passed else ExecutionStatus.FAILED,
            execution_result=summary,
            executed_at=utc_now(),
        )
    )
    if not validation.passed:
        incident.status = IncidentStatus.REOPENED
    session.commit()
