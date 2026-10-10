"""Scenario 01 steps 2 to 6 on in-memory SQLite, with no pauses."""

import logging
import re

import pytest
from sqlmodel import Session, SQLModel, create_engine, select

import app.models  # noqa: F401  (registers the tables on SQLModel.metadata)
from app.models.business import Inventory, ReplenishmentRecommendation
from app.models.common import utc_now
from app.models.configuration import ConfigurationChange, EntityType, ProductSupplier
from app.models.support import Deployment, SupportTicket, TicketStatus
from simulations.scenario_01_supplier_inactive import ScenarioError, play_scenario
from simulations.seed_data import build_seed_rows, seed_database


@pytest.fixture
def engine():
    engine = create_engine("sqlite://")
    SQLModel.metadata.create_all(engine)
    return engine


@pytest.fixture
def session(engine):
    with Session(engine) as session:
        seed_database(session, utc_now())
        yield session


@pytest.fixture(autouse=True)
def capture_product_logs(caplog):
    caplog.set_level(logging.INFO, logger="syncora")


def get_supplier_link(session: Session) -> ProductSupplier:
    statement = select(ProductSupplier).where(
        ProductSupplier.customer_id == 101, ProductSupplier.product_id == 501, ProductSupplier.supplier_id == 8001
    )
    return session.exec(statement).one()


def lines_for_run(log_text: str, run_id: str) -> list[str]:
    return [line for line in log_text.splitlines() if f"run_id={run_id}" in line]


def test_scenario_ends_with_no_recommendation_and_an_open_ticket(session):
    play_scenario(session, pause_seconds=0)

    remaining = session.exec(
        select(ReplenishmentRecommendation).where(
            ReplenishmentRecommendation.product_id == 501, ReplenishmentRecommendation.warehouse_id == 1
        )
    ).all()
    assert remaining == []

    ticket = session.get(SupportTicket, "TKT-1001")
    assert (ticket.customer_id, ticket.status) == (101, TicketStatus.OPEN)
    assert ticket.subject == "BRK-102 not showing in replenishment recommendations (Bengaluru DC)"


def test_config_change_records_the_import(session):
    timeline = play_scenario(session, pause_seconds=0)

    # The seed data already holds an older, harmless change from the same import file, so filter on the field.
    change = session.exec(select(ConfigurationChange).where(ConfigurationChange.field_name == "is_active")).one()
    assert (change.entity_type, change.changed_by) == (EntityType.PRODUCT_SUPPLIER, "atlas_supplier_config.csv")
    assert (change.old_value, change.new_value) == ("1", "0")
    assert change.changed_at == timeline.config_changed_at
    assert get_supplier_link(session).is_active is False


def test_config_change_uses_the_real_product_supplier_id(engine):
    # Shift every product_supplier_id, so a hardcoded entity_id of 1 would point at the wrong row.
    seed_rows = build_seed_rows(utc_now())
    for row in seed_rows:
        if isinstance(row, ProductSupplier):
            row.product_supplier_id += 100
    with Session(engine) as session:
        session.add_all(seed_rows)
        session.commit()

        play_scenario(session, pause_seconds=0)

        change = session.exec(select(ConfigurationChange).where(ConfigurationChange.field_name == "is_active")).one()
        assert change.entity_id == get_supplier_link(session).product_supplier_id == 101


def test_decoy_deployment_is_30_minutes_before_the_healthy_run(session):
    timeline = play_scenario(session, pause_seconds=0)

    deployment = session.exec(select(Deployment).where(Deployment.version == "2.4.0")).one()
    assert deployment.previous_version == "2.3.1"
    assert (timeline.healthy_run_at - deployment.deployed_at).total_seconds() == 30 * 60


def test_events_happen_in_order(session):
    timeline = play_scenario(session, pause_seconds=0)

    assert timeline.deployed_at < timeline.healthy_run_at
    assert timeline.healthy_run_at <= timeline.config_changed_at <= timeline.failed_run_at
    assert timeline.failed_run_at <= timeline.ticket_created_at


def test_logs_show_a_healthy_run_then_no_eligible_supplier(session, caplog):
    timeline = play_scenario(session, pause_seconds=0)

    assert timeline.healthy_run_id != timeline.failed_run_id
    healthy_lines = "\n".join(lines_for_run(caplog.text, timeline.healthy_run_id))
    failed_lines = "\n".join(lines_for_run(caplog.text, timeline.failed_run_id))
    generated_pattern = r"product=501 warehouse=1 supplier=8001 .*recommended_qty=70 code=RECOMMENDATION_GENERATED"
    assert re.search(generated_pattern, healthy_lines)
    assert "product=501 warehouse=1 supplier=8001 code=NO_ELIGIBLE_SUPPLIER" in failed_lines


def test_scenario_stops_when_the_healthy_run_is_wrong(session):
    inventory = session.exec(select(Inventory).where(Inventory.product_id == 501, Inventory.warehouse_id == 1)).one()
    inventory.stock_qty = 85
    session.commit()

    with pytest.raises(ScenarioError, match="Step 2"):
        play_scenario(session, pause_seconds=0)


def test_utc_now_has_whole_seconds():
    assert utc_now().microsecond == 0
