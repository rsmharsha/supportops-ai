"""Investigation tools against Scenario 01, played on in-memory SQLite with the log written to a temporary file."""

import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlmodel import Session, SQLModel, create_engine

import app.models  # noqa: F401  (registers the tables on SQLModel.metadata)
from app.logging_setup import PRODUCT_LOGGER_NAME, build_file_handler
from app.models.common import utc_now
from app.models.configuration import EntityType
from app.services import replenishment_service
from simulations.scenario_01_supplier_inactive import ScenarioTimeline, play_scenario
from simulations.seed_data import seed_database
from tools import database_tools
from tools.common import ToolError
from tools.configuration_tools import get_configuration_changes, get_customer_settings, get_supplier_mappings
from tools.database_tools import find_product, find_warehouse, get_demand_history, get_replenishment_snapshot
from tools.deployment_tools import list_deployments
from tools.log_tools import get_run_log, parse_log_line, search_logs


@dataclass
class Incident:
    session: Session
    log_file: Path
    timeline: ScenarioTimeline


@pytest.fixture
def incident(tmp_path):
    log_file = tmp_path / "application.log"
    product_logger = logging.getLogger(PRODUCT_LOGGER_NAME)
    file_handler = build_file_handler(log_file)
    previous_level = product_logger.level
    product_logger.addHandler(file_handler)
    product_logger.setLevel(logging.INFO)

    engine = create_engine("sqlite://")
    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        seed_database(session, utc_now())
        timeline = play_scenario(session, pause_seconds=0)
        yield Incident(session=session, log_file=log_file, timeline=timeline)

    product_logger.removeHandler(file_handler)
    file_handler.close()
    product_logger.setLevel(previous_level)


def test_parse_log_line_reads_fields_and_quoted_message():
    line = (
        "2026-10-10 04:46:54 WARN service=ReplenishmentService run_id=c1940cf2 customer=101 product=501 "
        'code=NO_ELIGIBLE_SUPPLIER msg="Recommendation skipped"'
    )
    entry = parse_log_line(line)
    assert entry.timestamp == datetime(2026, 10, 10, 4, 46, 54, tzinfo=UTC)
    assert (entry.level, entry.code, entry.run_id) == ("WARN", "NO_ELIGIBLE_SUPPLIER", "c1940cf2")
    assert entry.message == "Recommendation skipped"
    assert entry.fields["product"] == "501"


def test_parse_log_line_ignores_other_formats():
    assert parse_log_line("Traceback (most recent call last):") is None


def test_search_logs_finds_both_affected_warehouses(incident):
    entries = search_logs(101, code="NO_ELIGIBLE_SUPPLIER", product_id=501, log_file=incident.log_file)

    assert {entry.fields["warehouse"] for entry in entries} == {"1", "2"}
    assert all(entry.level == "WARN" and entry.fields["supplier"] == "8001" for entry in entries)
    assert {entry.run_id for entry in entries} == {incident.timeline.failed_run_id}


def test_search_logs_never_returns_another_customers_lines(incident):
    assert search_logs(102, log_file=incident.log_file) == []
    assert search_logs(102, code="NO_ELIGIBLE_SUPPLIER", product_id=501, log_file=incident.log_file) == []


def test_search_logs_limit_keeps_the_most_recent(incident):
    [latest] = search_logs(101, code="RUN_COMPLETED", limit=1, log_file=incident.log_file)
    assert latest.run_id == incident.timeline.failed_run_id


def test_search_logs_since_is_utc(incident):
    in_the_future = utc_now() + timedelta(hours=1)
    assert search_logs(101, since=in_the_future, log_file=incident.log_file) == []
    # A naive datetime is read as UTC, so it gives the same answer as the aware one.
    assert search_logs(101, since=in_the_future.replace(tzinfo=None), log_file=incident.log_file) == []


def test_get_run_log_returns_the_whole_healthy_run(incident):
    entries = get_run_log(101, incident.timeline.healthy_run_id, log_file=incident.log_file)

    assert entries[0].code == "RUN_STARTED" and entries[-1].code == "RUN_COMPLETED"
    generated = [entry for entry in entries if entry.code == "RECOMMENDATION_GENERATED"]
    assert {"product": "501", "warehouse": "1", "recommended_qty": "70"}.items() <= generated[0].fields.items()


def test_get_run_log_for_another_customer_is_empty(incident):
    assert get_run_log(102, incident.timeline.healthy_run_id, log_file=incident.log_file) == []


def test_find_product_and_warehouse_from_ticket_words(incident):
    assert find_product(incident.session, 101, "brk-102").product_id == 501
    assert [match.warehouse_id for match in find_warehouse(incident.session, 101, "bengaluru")] == [1]


def test_find_product_of_another_customer_reveals_nothing(incident):
    with pytest.raises(ToolError) as error:
        find_product(incident.session, 101, "TRB-450")
    assert str(error.value) == "No product with part number TRB-450 for customer 101"


def test_snapshot_shows_valid_inputs_and_no_recommendation(incident):
    snapshot = get_replenishment_snapshot(incident.session, 101, 501, 1)

    assert (snapshot.stock_qty, snapshot.forecast_qty, snapshot.safety_stock_qty) == (20, 80, 10)
    assert snapshot.rule_enabled is True
    assert snapshot.expected_recommended_qty == 70
    assert snapshot.recommendations == []
    assert "supplier" not in str(snapshot.model_dump()).lower()


def test_snapshot_uses_the_services_formula():
    assert database_tools.calculate_recommended_qty is replenishment_service.calculate_recommended_qty


def test_snapshot_for_another_customers_product_reveals_nothing(incident):
    with pytest.raises(ToolError) as error:
        get_replenishment_snapshot(incident.session, 101, 601, 1)
    assert str(error.value) == "Product 601 not found for customer 101"
    assert "102" not in str(error.value) and "Nova" not in str(error.value)


def test_snapshot_for_another_customers_warehouse_reveals_nothing(incident):
    with pytest.raises(ToolError) as error:
        get_replenishment_snapshot(incident.session, 101, 501, 3)
    assert str(error.value) == "Warehouse 3 not found for customer 101"


def test_demand_history_has_six_months(incident):
    history = get_demand_history(incident.session, 101, 501, 1)
    assert len(history) == 6
    assert history == sorted(history, key=lambda point: point.period_start)


def test_supplier_mappings_show_8001_inactive(incident):
    mappings = get_supplier_mappings(incident.session, 101, 501)
    assert [(mapping.supplier_id, mapping.is_active) for mapping in mappings] == [(8001, False)]


def test_configuration_changes_point_at_product_and_supplier(incident):
    changes = get_configuration_changes(incident.session, 101, since=incident.timeline.config_changed_at)

    [change] = changes
    assert (change.entity_type, change.field_name, change.old_value, change.new_value) == (
        EntityType.PRODUCT_SUPPLIER, "is_active", "1", "0"
    )
    assert (change.product_id, change.supplier_id, change.changed_by) == (501, 8001, "atlas_supplier_config.csv")


def test_configuration_changes_stay_within_the_customer(incident):
    # Seed data: change 1 is Atlas's old lead time change, change 2 is Nova's. The scenario adds change 3 for Atlas.
    assert {change.change_id for change in get_configuration_changes(incident.session, 101)} == {1, 3}
    assert {change.change_id for change in get_configuration_changes(incident.session, 102)} == {2}


def test_customer_settings(incident):
    settings = get_customer_settings(incident.session, 101)
    assert (settings.customer_name, settings.replenishment_enabled, settings.timezone) == (
        "Atlas Machinery", True, "Asia/Kolkata"
    )


def test_deployments_are_marked_platform_wide(incident):
    result = list_deployments(incident.session, 101, service_name="ReplenishmentService")

    assert result.scope == "platform-wide"
    versions = [(row.version, row.previous_version) for row in result.deployments]
    assert versions == [("2.3.1", "2.3.0"), ("2.4.0", "2.3.1")]
    decoy = result.deployments[-1]
    assert decoy.deployed_at == incident.timeline.healthy_run_at - timedelta(minutes=30)
    # Platform-wide, so another customer sees the same deployments.
    assert list_deployments(incident.session, 102).deployments == list_deployments(incident.session, 101).deployments


def test_unknown_customer_is_rejected(incident):
    with pytest.raises(ToolError, match="Customer 999 not found"):
        list_deployments(incident.session, 999)


def test_tools_never_change_the_database(incident):
    session = incident.session
    find_product(session, 101, "BRK-102")
    find_warehouse(session, 101, "Bengaluru")
    get_replenishment_snapshot(session, 101, 501, 1)
    get_demand_history(session, 101, 501, 1)
    get_supplier_mappings(session, 101, 501)
    get_configuration_changes(session, 101)
    get_customer_settings(session, 101)
    list_deployments(session, 101)

    assert not session.new and not session.dirty and not session.deleted
