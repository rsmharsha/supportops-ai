import logging
import uuid
from dataclasses import dataclass
from datetime import date, datetime
from enum import StrEnum

from sqlmodel import Session, delete, select

from app.logging_setup import log_event
from app.models.business import Product, ProductStatus, ReasonCode, RecommendationStatus, ReplenishmentRecommendation
from app.models.common import utc_now
from app.models.configuration import CustomerSettings, ReplenishmentRule
from app.services.forecast_service import get_forecast, month_start
from app.services.inventory_service import get_inventory
from app.services.supplier_service import choose_supplier, get_supplier_links

SERVICE_NAME = "ReplenishmentService"

logger = logging.getLogger("syncora.replenishment")


class ReplenishmentCode(StrEnum):
    RUN_STARTED = "RUN_STARTED"
    RUN_COMPLETED = "RUN_COMPLETED"
    RECOMMENDATION_GENERATED = "RECOMMENDATION_GENERATED"
    NO_REPLENISHMENT_NEEDED = "NO_REPLENISHMENT_NEEDED"
    REPLENISHMENT_DISABLED = "REPLENISHMENT_DISABLED"
    RULE_DISABLED = "RULE_DISABLED"
    PRODUCT_INACTIVE = "PRODUCT_INACTIVE"
    INVENTORY_NOT_FOUND = "INVENTORY_NOT_FOUND"
    FORECAST_MISSING = "FORECAST_MISSING"
    NO_ELIGIBLE_SUPPLIER = "NO_ELIGIBLE_SUPPLIER"


class UnknownCustomerError(Exception):
    """Raised when a run is requested for a customer that has no settings row."""


@dataclass
class RunSummary:
    run_id: str
    customer_id: int
    generated: int = 0
    not_needed: int = 0
    skipped: int = 0


def calculate_recommended_qty(forecast_qty: int, safety_stock_qty: int, stock_qty: int) -> int:
    """How much to order so stock covers the forecast plus safety stock. Never negative."""
    target_qty = forecast_qty + safety_stock_qty
    return max(target_qty - stock_qty, 0)


def log_run_event(run_id: str, level: int, code: ReplenishmentCode, msg: str, **fields) -> None:
    log_event(logger, level, code, msg, service=SERVICE_NAME, run_id=run_id, **fields)


def run_replenishment(
    session: Session,
    customer_id: int,
    product_id: int | None = None,
    warehouse_id: int | None = None,
    now: datetime | None = None,
) -> RunSummary:
    """Plan replenishment for a customer, optionally for one product and/or warehouse. The caller commits."""
    now = now or utc_now()
    summary = RunSummary(run_id=uuid.uuid4().hex[:8], customer_id=customer_id)
    scope = {"customer": customer_id, "product": product_id, "warehouse": warehouse_id}

    settings = session.get(CustomerSettings, customer_id)
    if settings is None:
        raise UnknownCustomerError(f"Customer {customer_id} has no settings, so replenishment cannot run.")

    log_run_event(summary.run_id, logging.INFO, ReplenishmentCode.RUN_STARTED, "Replenishment run started", **scope)
    if settings.replenishment_enabled:
        delete_generated_recommendations(session, customer_id, product_id, warehouse_id)
        for rule in get_rules_in_scope(session, customer_id, product_id, warehouse_id):
            code = plan_location(session, rule, month_start(now), summary.run_id)
            count_result(summary, code)
    else:
        log_run_event(
            summary.run_id,
            logging.WARNING,
            ReplenishmentCode.REPLENISHMENT_DISABLED,
            "Replenishment is disabled for this customer, nothing planned",
            customer=customer_id,
        )
    log_run_event(
        summary.run_id,
        logging.INFO,
        ReplenishmentCode.RUN_COMPLETED,
        "Replenishment run completed",
        **scope,
        generated=summary.generated,
        not_needed=summary.not_needed,
        skipped=summary.skipped,
    )
    return summary


def delete_generated_recommendations(
    session: Session, customer_id: int, product_id: int | None, warehouse_id: int | None
) -> None:
    # Only GENERATED rows are replaced. APPROVED and ORDERED rows are decisions someone made and are never touched.
    statement = delete(ReplenishmentRecommendation).where(
        ReplenishmentRecommendation.customer_id == customer_id,
        ReplenishmentRecommendation.status == RecommendationStatus.GENERATED,
    )
    if product_id is not None:
        statement = statement.where(ReplenishmentRecommendation.product_id == product_id)
    if warehouse_id is not None:
        statement = statement.where(ReplenishmentRecommendation.warehouse_id == warehouse_id)
    session.exec(statement)


def list_recommendations(
    session: Session,
    customer_id: int,
    product_id: int | None = None,
    warehouse_id: int | None = None,
    status: RecommendationStatus | None = None,
) -> list[ReplenishmentRecommendation]:
    statement = select(ReplenishmentRecommendation).where(ReplenishmentRecommendation.customer_id == customer_id)
    if product_id is not None:
        statement = statement.where(ReplenishmentRecommendation.product_id == product_id)
    if warehouse_id is not None:
        statement = statement.where(ReplenishmentRecommendation.warehouse_id == warehouse_id)
    if status is not None:
        statement = statement.where(ReplenishmentRecommendation.status == status)
    statement = statement.order_by(ReplenishmentRecommendation.product_id, ReplenishmentRecommendation.warehouse_id)
    return list(session.exec(statement).all())


def get_rules_in_scope(
    session: Session, customer_id: int, product_id: int | None, warehouse_id: int | None
) -> list[ReplenishmentRule]:
    statement = select(ReplenishmentRule).where(ReplenishmentRule.customer_id == customer_id)
    if product_id is not None:
        statement = statement.where(ReplenishmentRule.product_id == product_id)
    if warehouse_id is not None:
        statement = statement.where(ReplenishmentRule.warehouse_id == warehouse_id)
    statement = statement.order_by(ReplenishmentRule.product_id, ReplenishmentRule.warehouse_id)
    return list(session.exec(statement).all())


def plan_location(session: Session, rule: ReplenishmentRule, forecast_period: date, run_id: str) -> ReplenishmentCode:
    """Plan one product at one warehouse. Returns the code that was logged."""
    location = {"customer": rule.customer_id, "product": rule.product_id, "warehouse": rule.warehouse_id}

    if not rule.enabled:
        return log_skip(run_id, ReplenishmentCode.RULE_DISABLED, location)

    product = session.get(Product, rule.product_id)
    if product.status == ProductStatus.INACTIVE:
        return log_skip(run_id, ReplenishmentCode.PRODUCT_INACTIVE, location)

    inventory = get_inventory(session, rule.customer_id, rule.product_id, rule.warehouse_id)
    if inventory is None:
        return log_skip(run_id, ReplenishmentCode.INVENTORY_NOT_FOUND, location)

    forecast = get_forecast(session, rule.customer_id, rule.product_id, rule.warehouse_id, forecast_period)
    if forecast is None:
        return log_skip(run_id, ReplenishmentCode.FORECAST_MISSING, location, forecast_period=forecast_period)

    supplier_links = get_supplier_links(session, rule.customer_id, rule.product_id)
    chosen_link = choose_supplier(supplier_links)
    if chosen_link is None:
        # Name the mapped but inactive suppliers, so whoever reads the log knows where to look.
        inactive_supplier_ids = ",".join(str(link.supplier_id) for link in supplier_links) or None
        return log_skip(run_id, ReplenishmentCode.NO_ELIGIBLE_SUPPLIER, location, supplier=inactive_supplier_ids)

    quantities = {
        "stock_qty": inventory.stock_qty,
        "forecast_qty": forecast.forecast_qty,
        "safety_stock_qty": rule.safety_stock_qty,
    }
    recommended_qty = calculate_recommended_qty(forecast.forecast_qty, rule.safety_stock_qty, inventory.stock_qty)
    if recommended_qty == 0:
        log_run_event(
            run_id,
            logging.INFO,
            ReplenishmentCode.NO_REPLENISHMENT_NEEDED,
            "Stock covers forecast and safety stock",
            **location,
            **quantities,
        )
        return ReplenishmentCode.NO_REPLENISHMENT_NEEDED

    session.add(
        ReplenishmentRecommendation(
            customer_id=rule.customer_id,
            product_id=rule.product_id,
            warehouse_id=rule.warehouse_id,
            supplier_id=chosen_link.supplier_id,
            **quantities,
            recommended_qty=recommended_qty,
            reason_code=ReasonCode.LOW_STOCK,
        )
    )
    log_run_event(
        run_id,
        logging.INFO,
        ReplenishmentCode.RECOMMENDATION_GENERATED,
        "Recommendation generated",
        **location,
        supplier=chosen_link.supplier_id,
        **quantities,
        recommended_qty=recommended_qty,
    )
    return ReplenishmentCode.RECOMMENDATION_GENERATED


def log_skip(run_id: str, code: ReplenishmentCode, location: dict, **extra_fields) -> ReplenishmentCode:
    log_run_event(run_id, logging.WARNING, code, "Recommendation skipped", **location, **extra_fields)
    return code


def count_result(summary: RunSummary, code: ReplenishmentCode) -> None:
    if code == ReplenishmentCode.RECOMMENDATION_GENERATED:
        summary.generated += 1
    elif code == ReplenishmentCode.NO_REPLENISHMENT_NEEDED:
        summary.not_needed += 1
    else:
        summary.skipped += 1
