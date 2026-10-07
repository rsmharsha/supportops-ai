from datetime import UTC, date, datetime

import pytest
from sqlmodel import SQLModel

from app.models.business import DemandForecast, DemandHistory, Inventory, Product, ProductStatus, Supplier, Warehouse
from app.models.configuration import CustomerSettings, ProductSupplier, ReplenishmentRule
from simulations.seed_data import build_seed_rows, subtract_months

# March, so the six months of demand history cross into the previous year.
FIXED_NOW = datetime(2026, 3, 15, 10, 0, tzinfo=UTC)


@pytest.fixture
def seed_rows() -> list[SQLModel]:
    return build_seed_rows(FIXED_NOW)


def rows_of_type(rows: list[SQLModel], model: type[SQLModel]) -> list:
    return [row for row in rows if isinstance(row, model)]


def rows_at_location(rows: list[SQLModel], model: type[SQLModel], product_id: int, warehouse_id: int) -> list:
    return [
        row
        for row in rows_of_type(rows, model)
        if row.product_id == product_id and row.warehouse_id == warehouse_id
    ]


def test_subtract_months_crosses_year_boundary():
    assert subtract_months(date(2026, 3, 1), 6) == date(2025, 9, 1)
    assert subtract_months(date(2026, 1, 1), 1) == date(2025, 12, 1)


def test_every_row_references_its_own_customer(seed_rows):
    product_owners = {row.product_id: row.customer_id for row in rows_of_type(seed_rows, Product)}
    warehouse_owners = {row.warehouse_id: row.customer_id for row in rows_of_type(seed_rows, Warehouse)}
    supplier_owners = {row.supplier_id: row.customer_id for row in rows_of_type(seed_rows, Supplier)}

    for row in seed_rows:
        if hasattr(row, "product_id"):
            assert product_owners[row.product_id] == row.customer_id, row
        if hasattr(row, "warehouse_id"):
            assert warehouse_owners[row.warehouse_id] == row.customer_id, row
        if hasattr(row, "supplier_id"):
            assert supplier_owners[row.supplier_id] == row.customer_id, row


def test_scenario_01_starting_point(seed_rows):
    [inventory] = rows_at_location(seed_rows, Inventory, product_id=501, warehouse_id=1)
    [forecast] = rows_at_location(seed_rows, DemandForecast, product_id=501, warehouse_id=1)
    [rule] = rows_at_location(seed_rows, ReplenishmentRule, product_id=501, warehouse_id=1)
    suppliers_for_501 = [row for row in rows_of_type(seed_rows, ProductSupplier) if row.product_id == 501]

    assert inventory.customer_id == 101
    assert (inventory.stock_qty, forecast.forecast_qty, rule.safety_stock_qty) == (20, 80, 10)
    assert [(row.supplier_id, row.is_active) for row in suppliers_for_501] == [(8001, True)]


def test_forecasts_use_the_current_month(seed_rows):
    forecast_periods = {row.forecast_period for row in rows_of_type(seed_rows, DemandForecast)}
    assert forecast_periods == {date(2026, 3, 1)}


def test_demand_history_covers_the_six_previous_months(seed_rows):
    history = rows_at_location(seed_rows, DemandHistory, product_id=501, warehouse_id=1)
    expected_periods = [subtract_months(date(2026, 3, 1), months_ago) for months_ago in range(6, 0, -1)]
    assert sorted(row.period_start for row in history) == expected_periods


def test_healthy_data_has_no_skip_conditions(seed_rows):
    assert all(row.status == ProductStatus.ACTIVE for row in rows_of_type(seed_rows, Product))
    assert all(row.replenishment_enabled for row in rows_of_type(seed_rows, CustomerSettings))
    assert all(row.enabled for row in rows_of_type(seed_rows, ReplenishmentRule))

    active_supplier_products = {row.product_id for row in rows_of_type(seed_rows, ProductSupplier) if row.is_active}
    for inventory in rows_of_type(seed_rows, Inventory):
        location = {"product_id": inventory.product_id, "warehouse_id": inventory.warehouse_id}
        assert len(rows_at_location(seed_rows, DemandForecast, **location)) == 1
        assert len(rows_at_location(seed_rows, ReplenishmentRule, **location)) == 1
        assert inventory.product_id in active_supplier_products
