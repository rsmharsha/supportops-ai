"""Plain-Python validation of a fix: does every affected location now behave as the replenishment formula says?"""

from pathlib import Path

from pydantic import BaseModel
from sqlmodel import Session, select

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
)
from app.services.forecast_service import get_forecast, month_start
from app.services.inventory_service import get_inventory
from app.services.replenishment_service import ReplenishmentCode, calculate_recommended_qty, list_recommendations
from tools.log_tools import get_run_log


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
