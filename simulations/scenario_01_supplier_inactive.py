"""Scenario 01: a config import deactivates the only eligible supplier for BRK-102 at Bengaluru DC."""

import argparse
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timedelta

from pinecone.exceptions import PineconeException
from sqlalchemy import Engine
from sqlalchemy.exc import OperationalError
from sqlmodel import Session, select

from app.config import ConfigError
from app.database.engine import get_engine
from app.logging_setup import LOG_FILE, configure_logging
from app.models.business import ReplenishmentRecommendation
from app.models.common import utc_now
from app.models.configuration import ChangeSource, ConfigurationChange, EntityType, ProductSupplier
from app.models.support import Deployment, DeploymentStatus, SupportTicket
from app.services.replenishment_service import RunSummary, run_replenishment
from scripts.reset_environment import UnsafeResetError, reset_environment

CUSTOMER_ID = 101
PRODUCT_ID = 501
WAREHOUSE_ID = 1
SUPPLIER_ID = 8001
EXPECTED_HEALTHY_QTY = 70
IMPORT_FILE = "atlas_supplier_config.csv"
DECOY_DEPLOYED_BEFORE_HEALTHY_RUN = timedelta(minutes=30)
TICKET_ID = "TKT-1001"
TICKET_SUBJECT = "BRK-102 not showing in replenishment recommendations (Bengaluru DC)"
TICKET_DESCRIPTION = (
    "Part BRK-102 is not appearing in replenishment recommendations for Bengaluru DC since this morning, "
    "even though stock is very low."
)
# Timestamps have whole-second precision, so steps are spaced out to keep their order unambiguous.
PAUSE_SECONDS = 2


class ScenarioError(Exception):
    """Raised when a step does not leave the data in the state the scenario expects."""


@dataclass
class ScenarioTimeline:
    deployed_at: datetime
    healthy_run_at: datetime
    healthy_run_id: str
    config_changed_at: datetime
    failed_run_at: datetime
    failed_run_id: str
    ticket_created_at: datetime


def get_scenario_recommendation(session: Session) -> ReplenishmentRecommendation | None:
    statement = select(ReplenishmentRecommendation).where(
        ReplenishmentRecommendation.customer_id == CUSTOMER_ID,
        ReplenishmentRecommendation.product_id == PRODUCT_ID,
        ReplenishmentRecommendation.warehouse_id == WAREHOUSE_ID,
    )
    return session.exec(statement).one_or_none()


def run_healthy_replenishment(session: Session) -> tuple[datetime, RunSummary]:
    started_at = utc_now()
    summary = run_replenishment(session, CUSTOMER_ID)
    session.commit()

    recommendation = get_scenario_recommendation(session)
    found_qty = recommendation.recommended_qty if recommendation else None
    if found_qty != EXPECTED_HEALTHY_QTY:
        raise ScenarioError(
            f"Step 2: expected a recommendation of {EXPECTED_HEALTHY_QTY} for product {PRODUCT_ID} "
            f"at warehouse {WAREHOUSE_ID}, found {found_qty}."
        )
    return started_at, summary


def insert_decoy_deployment(session: Session, healthy_run_at: datetime) -> Deployment:
    deployment = Deployment(
        service_name="ReplenishmentService",
        version="2.4.0",
        previous_version="2.3.1",
        environment="production",
        deployed_at=healthy_run_at - DECOY_DEPLOYED_BEFORE_HEALTHY_RUN,
        deployed_by="ci-pipeline",
        status=DeploymentStatus.SUCCESS,
        change_summary="Refactored supplier eligibility logic",
    )
    session.add(deployment)
    session.commit()
    return deployment


def simulate_config_import(session: Session) -> ConfigurationChange:
    statement = select(ProductSupplier).where(
        ProductSupplier.customer_id == CUSTOMER_ID,
        ProductSupplier.product_id == PRODUCT_ID,
        ProductSupplier.supplier_id == SUPPLIER_ID,
    )
    supplier_link = session.exec(statement).one_or_none()
    if supplier_link is None or not supplier_link.is_active:
        raise ScenarioError(
            f"Step 4: expected an active product_suppliers row for customer {CUSTOMER_ID}, "
            f"product {PRODUCT_ID}, supplier {SUPPLIER_ID}."
        )

    supplier_link.is_active = False
    change = ConfigurationChange(
        customer_id=CUSTOMER_ID,
        entity_type=EntityType.PRODUCT_SUPPLIER,
        entity_id=supplier_link.product_supplier_id,
        field_name="is_active",
        old_value="1",
        new_value="0",
        change_source=ChangeSource.IMPORT,
        changed_by=IMPORT_FILE,
        changed_at=utc_now(),
    )
    session.add(change)
    session.commit()
    return change


def run_failing_replenishment(session: Session) -> tuple[datetime, RunSummary]:
    started_at = utc_now()
    summary = run_replenishment(session, CUSTOMER_ID)
    session.commit()

    if get_scenario_recommendation(session) is not None:
        raise ScenarioError(
            f"Step 5: product {PRODUCT_ID} at warehouse {WAREHOUSE_ID} still has a recommendation "
            f"after supplier {SUPPLIER_ID} was deactivated."
        )
    return started_at, summary


def create_ticket(session: Session) -> SupportTicket:
    ticket = SupportTicket(
        ticket_id=TICKET_ID,
        customer_id=CUSTOMER_ID,
        subject=TICKET_SUBJECT,
        description=TICKET_DESCRIPTION,
    )
    session.add(ticket)
    session.commit()
    return ticket


def play_scenario(session: Session, pause_seconds: float = PAUSE_SECONDS) -> ScenarioTimeline:
    """Steps 2 to 6, starting from healthy seed data."""
    healthy_run_at, healthy_summary = run_healthy_replenishment(session)
    deployment = insert_decoy_deployment(session, healthy_run_at)
    time.sleep(pause_seconds)
    change = simulate_config_import(session)
    time.sleep(pause_seconds)
    failed_run_at, failed_summary = run_failing_replenishment(session)
    time.sleep(pause_seconds)
    ticket = create_ticket(session)

    return ScenarioTimeline(
        deployed_at=deployment.deployed_at,
        healthy_run_at=healthy_run_at,
        healthy_run_id=healthy_summary.run_id,
        config_changed_at=change.changed_at,
        failed_run_at=failed_run_at,
        failed_run_id=failed_summary.run_id,
        ticket_created_at=ticket.created_at,
    )


def run_scenario(engine: Engine, keep_learned_incidents: bool = False) -> ScenarioTimeline:
    reset_environment(engine, clear_learned_incidents=not keep_learned_incidents)
    with Session(engine) as session:
        return play_scenario(session)


def print_timeline(timeline: ScenarioTimeline) -> None:
    print("Scenario 01 complete. Timeline (UTC):")
    print(f"  {timeline.deployed_at:%H:%M:%S}  ReplenishmentService 2.4.0 deployed (decoy, backdated)")
    print(
        f"  {timeline.healthy_run_at:%H:%M:%S}  replenishment run {timeline.healthy_run_id}: "
        f"product {PRODUCT_ID} at warehouse {WAREHOUSE_ID} gets {EXPECTED_HEALTHY_QTY}"
    )
    print(
        f"  {timeline.config_changed_at:%H:%M:%S}  config import {IMPORT_FILE}: "
        f"supplier {SUPPLIER_ID} for product {PRODUCT_ID} set inactive"
    )
    print(
        f"  {timeline.failed_run_at:%H:%M:%S}  replenishment run {timeline.failed_run_id}: "
        f"product {PRODUCT_ID} skipped with NO_ELIGIBLE_SUPPLIER"
    )
    print(f"  {timeline.ticket_created_at:%H:%M:%S}  ticket {TICKET_ID} opened by Atlas Machinery")
    print(f"Log: {LOG_FILE}")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Reset the lab and play Scenario 01.")
    parser.add_argument(
        "--keep-learned-incidents",
        action="store_true",
        help="Keep incidents resolved in earlier runs searchable, to show the system learning from them",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    configure_logging()
    try:
        engine = get_engine()
    except ConfigError as error:
        print(f"Config problem: {error}")
        return 1

    try:
        timeline = run_scenario(engine, keep_learned_incidents=args.keep_learned_incidents)
    except (UnsafeResetError, ScenarioError) as error:
        print(error)
        return 1
    except OperationalError as error:
        print(f"Database error: {error.orig}")
        return 1
    except PineconeException as error:
        print(f"Pinecone error while clearing resolved incidents: {error}")
        return 1
    finally:
        engine.dispose()

    print_timeline(timeline)
    return 0


if __name__ == "__main__":
    sys.exit(main())
