from datetime import date, datetime

from pydantic import BaseModel, ConfigDict
from sqlmodel import Session, func, or_, select

from app.models.business import (
    DemandHistory,
    Product,
    ProductStatus,
    RecommendationStatus,
    Warehouse,
)
from app.models.common import utc_now
from app.models.configuration import ReplenishmentRule
from app.services.forecast_service import get_forecast, month_start
from app.services.inventory_service import get_inventory
from app.services.replenishment_service import calculate_recommended_qty, list_recommendations
from tools.common import ToolError, require_customer, require_product, require_warehouse


class ProductMatch(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    product_id: int
    part_number: str
    description: str
    status: ProductStatus


class WarehouseMatch(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    warehouse_id: int
    warehouse_code: str
    warehouse_name: str
    city: str
    region: str


class RecommendationSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    recommendation_id: int
    recommended_qty: int
    status: RecommendationStatus
    created_at: datetime


class ReplenishmentSnapshot(BaseModel):
    """Everything replenishment uses for one product at one warehouse, except supplier eligibility."""

    customer_id: int
    product_id: int
    part_number: str
    product_status: ProductStatus
    warehouse_id: int
    warehouse_name: str
    stock_qty: int | None
    forecast_period: date
    forecast_qty: int | None
    safety_stock_qty: int | None
    rule_enabled: bool | None
    # What the replenishment formula gives for these inputs. None when an input is missing.
    expected_recommended_qty: int | None
    recommendations: list[RecommendationSummary]


class DemandPoint(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    period_start: date
    demand_qty: int


def find_product(session: Session, customer_id: int, part_number: str) -> ProductMatch:
    """Look up a product by its part number, e.g. "BRK-102". Not case sensitive."""
    require_customer(session, customer_id)
    statement = select(Product).where(
        Product.customer_id == customer_id, func.lower(Product.part_number) == part_number.strip().lower()
    )
    product = session.exec(statement).one_or_none()
    if product is None:
        raise ToolError(f"No product with part number {part_number} for customer {customer_id}")
    return ProductMatch.model_validate(product)


def find_warehouse(session: Session, customer_id: int, name: str) -> list[WarehouseMatch]:
    """Find warehouses whose name, code or city contains the text, e.g. "Bengaluru". Not case sensitive."""
    require_customer(session, customer_id)
    search_text = name.strip()
    statement = (
        select(Warehouse)
        .where(
            Warehouse.customer_id == customer_id,
            or_(
                Warehouse.warehouse_name.icontains(search_text, autoescape=True),
                Warehouse.warehouse_code.icontains(search_text, autoescape=True),
                Warehouse.city.icontains(search_text, autoescape=True),
            ),
        )
        .order_by(Warehouse.warehouse_id)
    )
    warehouses = session.exec(statement).all()
    if not warehouses:
        raise ToolError(f"No warehouse matching '{name}' for customer {customer_id}")
    return [WarehouseMatch.model_validate(warehouse) for warehouse in warehouses]


def get_replenishment_snapshot(
    session: Session, customer_id: int, product_id: int, warehouse_id: int
) -> ReplenishmentSnapshot:
    """Stock, current-month forecast, safety stock, rule and recommendations for one product at one warehouse."""
    product = require_product(session, customer_id, product_id)
    warehouse = require_warehouse(session, customer_id, warehouse_id)
    forecast_period = month_start(utc_now())

    inventory = get_inventory(session, customer_id, product_id, warehouse_id)
    forecast = get_forecast(session, customer_id, product_id, warehouse_id, forecast_period)
    rule = session.exec(
        select(ReplenishmentRule).where(
            ReplenishmentRule.customer_id == customer_id,
            ReplenishmentRule.product_id == product_id,
            ReplenishmentRule.warehouse_id == warehouse_id,
        )
    ).one_or_none()

    expected_qty = None
    if inventory and forecast and rule:
        expected_qty = calculate_recommended_qty(forecast.forecast_qty, rule.safety_stock_qty, inventory.stock_qty)

    recommendations = list_recommendations(session, customer_id, product_id, warehouse_id)
    return ReplenishmentSnapshot(
        customer_id=customer_id,
        product_id=product_id,
        part_number=product.part_number,
        product_status=product.status,
        warehouse_id=warehouse_id,
        warehouse_name=warehouse.warehouse_name,
        stock_qty=inventory.stock_qty if inventory else None,
        forecast_period=forecast_period,
        forecast_qty=forecast.forecast_qty if forecast else None,
        safety_stock_qty=rule.safety_stock_qty if rule else None,
        rule_enabled=rule.enabled if rule else None,
        expected_recommended_qty=expected_qty,
        recommendations=[RecommendationSummary.model_validate(row) for row in recommendations],
    )


def get_demand_history(session: Session, customer_id: int, product_id: int, warehouse_id: int) -> list[DemandPoint]:
    """Monthly demand for one product at one warehouse, oldest month first."""
    require_product(session, customer_id, product_id)
    require_warehouse(session, customer_id, warehouse_id)
    statement = (
        select(DemandHistory)
        .where(
            DemandHistory.customer_id == customer_id,
            DemandHistory.product_id == product_id,
            DemandHistory.warehouse_id == warehouse_id,
        )
        .order_by(DemandHistory.period_start)
    )
    return [DemandPoint.model_validate(row) for row in session.exec(statement).all()]
