"""Full replenishment runs against an in-memory SQLite database loaded with the real seed data."""

import logging
import re
from datetime import UTC, datetime

import pytest
from sqlmodel import Session, SQLModel, create_engine, select

import app.models  # noqa: F401  (registers the tables on SQLModel.metadata)
from app.models.business import (
    Inventory,
    Product,
    ProductStatus,
    RecommendationStatus,
    ReplenishmentRecommendation,
)
from app.models.configuration import CustomerSettings, ProductSupplier, ReplenishmentRule
from app.services.replenishment_service import UnknownCustomerError, run_replenishment
from simulations.seed_data import seed_database

FIXED_NOW = datetime(2026, 3, 15, 10, 0, tzinfo=UTC)


@pytest.fixture
def session():
    engine = create_engine("sqlite://")
    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        seed_database(session, FIXED_NOW)
        yield session


@pytest.fixture(autouse=True)
def capture_product_logs(caplog):
    # The product logger only writes INFO lines once configured, so tests turn INFO on for caplog.
    caplog.set_level(logging.INFO, logger="syncora")


def recommendations_for(session: Session, product_id: int, warehouse_id: int) -> list[ReplenishmentRecommendation]:
    statement = select(ReplenishmentRecommendation).where(
        ReplenishmentRecommendation.product_id == product_id,
        ReplenishmentRecommendation.warehouse_id == warehouse_id,
    )
    return list(session.exec(statement).all())


def get_one(session: Session, model, **filters):
    statement = select(model).filter_by(**filters)
    return session.exec(statement).one()


def test_healthy_run_generates_70_for_scenario_row(session, caplog):
    summary = run_replenishment(session, customer_id=101, now=FIXED_NOW)

    [recommendation] = recommendations_for(session, product_id=501, warehouse_id=1)
    assert (recommendation.supplier_id, recommendation.recommended_qty) == (8001, 70)
    assert (summary.generated, summary.not_needed, summary.skipped) == (2, 2, 0)
    assert "product=501 warehouse=1 supplier=8001" in caplog.text
    assert "recommended_qty=70 code=RECOMMENDATION_GENERATED" in caplog.text


def test_every_line_of_a_run_shares_its_run_id(session, caplog):
    summary = run_replenishment(session, customer_id=101, now=FIXED_NOW)

    run_ids = re.findall(r"run_id=(\w+)", caplog.text)
    assert len(run_ids) == 6
    assert set(run_ids) == {summary.run_id}


def test_inactive_supplier_gives_no_eligible_supplier(session, caplog):
    get_one(session, ProductSupplier, product_id=501, supplier_id=8001).is_active = False

    run_replenishment(session, customer_id=101, now=FIXED_NOW)

    assert recommendations_for(session, product_id=501, warehouse_id=1) == []
    assert "product=501 warehouse=1 supplier=8001 code=NO_ELIGIBLE_SUPPLIER" in caplog.text


def test_rerun_replaces_generated_rows_instead_of_adding(session):
    run_replenishment(session, customer_id=101, now=FIXED_NOW)
    run_replenishment(session, customer_id=101, now=FIXED_NOW)

    assert len(recommendations_for(session, product_id=501, warehouse_id=1)) == 1


def test_failed_run_removes_the_earlier_generated_row(session):
    run_replenishment(session, customer_id=101, now=FIXED_NOW)
    get_one(session, ProductSupplier, product_id=501, supplier_id=8001).is_active = False

    run_replenishment(session, customer_id=101, now=FIXED_NOW)

    assert recommendations_for(session, product_id=501, warehouse_id=1) == []


def test_approved_rows_are_never_replaced(session):
    run_replenishment(session, customer_id=101, now=FIXED_NOW)
    [recommendation] = recommendations_for(session, product_id=501, warehouse_id=1)
    recommendation.status = RecommendationStatus.APPROVED

    run_replenishment(session, customer_id=101, now=FIXED_NOW)

    statuses = sorted(row.status for row in recommendations_for(session, product_id=501, warehouse_id=1))
    assert statuses == [RecommendationStatus.APPROVED, RecommendationStatus.GENERATED]


def test_scoped_run_only_replaces_rows_in_its_scope(session):
    run_replenishment(session, customer_id=101, now=FIXED_NOW)
    get_one(session, ProductSupplier, product_id=502, supplier_id=8002).is_active = False
    get_one(session, ProductSupplier, product_id=502, supplier_id=8003).is_active = False

    run_replenishment(session, customer_id=101, product_id=501, warehouse_id=1, now=FIXED_NOW)

    assert len(recommendations_for(session, product_id=502, warehouse_id=1)) == 1


def test_other_customers_are_not_touched(session):
    run_replenishment(session, customer_id=102, now=FIXED_NOW)
    run_replenishment(session, customer_id=101, now=FIXED_NOW)

    nova_rows = session.exec(select(ReplenishmentRecommendation).where(ReplenishmentRecommendation.customer_id == 102))
    assert len(nova_rows.all()) == 2


def test_disabled_customer_changes_nothing(session, caplog):
    run_replenishment(session, customer_id=101, now=FIXED_NOW)
    session.get(CustomerSettings, 101).replenishment_enabled = False

    summary = run_replenishment(session, customer_id=101, now=FIXED_NOW)

    assert summary.generated == 0
    assert len(recommendations_for(session, product_id=501, warehouse_id=1)) == 1
    assert "code=REPLENISHMENT_DISABLED" in caplog.text


def test_disabled_rule_is_skipped(session, caplog):
    get_one(session, ReplenishmentRule, product_id=501, warehouse_id=1).enabled = False

    run_replenishment(session, customer_id=101, now=FIXED_NOW)

    assert recommendations_for(session, product_id=501, warehouse_id=1) == []
    assert "product=501 warehouse=1 code=RULE_DISABLED" in caplog.text


def test_inactive_product_is_skipped(session, caplog):
    session.get(Product, 501).status = ProductStatus.INACTIVE

    run_replenishment(session, customer_id=101, now=FIXED_NOW)

    assert recommendations_for(session, product_id=501, warehouse_id=1) == []
    assert "product=501 warehouse=1 code=PRODUCT_INACTIVE" in caplog.text


def test_missing_inventory_is_skipped(session, caplog):
    session.delete(get_one(session, Inventory, product_id=501, warehouse_id=1))

    run_replenishment(session, customer_id=101, now=FIXED_NOW)

    assert recommendations_for(session, product_id=501, warehouse_id=1) == []
    assert "product=501 warehouse=1 code=INVENTORY_NOT_FOUND" in caplog.text


def test_forecast_for_another_month_counts_as_missing(session, caplog):
    run_replenishment(session, customer_id=101, now=datetime(2026, 4, 2, 9, 0, tzinfo=UTC))

    assert recommendations_for(session, product_id=501, warehouse_id=1) == []
    assert "product=501 warehouse=1 forecast_period=2026-04-01 code=FORECAST_MISSING" in caplog.text


def test_unknown_customer_raises(session):
    with pytest.raises(UnknownCustomerError):
        run_replenishment(session, customer_id=999, now=FIXED_NOW)
