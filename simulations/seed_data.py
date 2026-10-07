"""Healthy seed data for the three fictional customers. Nothing here should cause a replenishment skip."""

from datetime import date, datetime, timedelta

from sqlmodel import Session, SQLModel

from app.models.business import Customer, DemandForecast, DemandHistory, Inventory, Product, Supplier, Warehouse
from app.models.configuration import (
    ChangeSource,
    ConfigurationChange,
    CustomerSettings,
    EntityType,
    ProductSupplier,
    ReplenishmentRule,
)
from app.models.support import Deployment, DeploymentStatus

# (customer_id, customer_code, customer_name, timezone)
CUSTOMERS = [
    (101, "ATLAS", "Atlas Machinery", "Asia/Kolkata"),
    (102, "NOVA", "Nova Trucks", "Europe/Berlin"),
    (103, "PRIME", "Prime Equipment", "America/Chicago"),
]

# (warehouse_id, customer_id, warehouse_code, warehouse_name, city, region)
WAREHOUSES = [
    (1, 101, "BLR-DC", "Bengaluru DC", "Bengaluru", "South India"),
    (2, 101, "PNQ-DC", "Pune DC", "Pune", "West India"),
    (3, 102, "HAM-DC", "Hamburg DC", "Hamburg", "North Germany"),
    (4, 102, "MUC-DC", "Munich DC", "Munich", "South Germany"),
    (5, 103, "CHI-DC", "Chicago DC", "Chicago", "Midwest"),
    (6, 103, "DAL-DC", "Dallas DC", "Dallas", "Southwest"),
]

# (supplier_id, customer_id, supplier_code, supplier_name, region)
SUPPLIERS = [
    (8001, 101, "DBS", "Deccan Brake Systems", "South India"),
    (8002, 101, "WHL", "Western Hydraulics", "West India"),
    (8003, 101, "SIS", "Sahyadri Industrial Supply", "West India"),
    (8101, 102, "HDP", "Hanse Drive Parts", "North Germany"),
    (8102, 102, "ALB", "Alpine Bearings", "South Germany"),
    (8201, 103, "LES", "Lakeshore Engine Supply", "Midwest"),
    (8202, 103, "LSE", "Lone Star Electrical", "Southwest"),
]

# (product_id, customer_id, part_number, description)
PRODUCTS = [
    (501, 101, "BRK-102", "Brake pad set, front axle"),
    (502, 101, "HYD-210", "Hydraulic pump seal kit"),
    (503, 101, "FLT-330", "Engine oil filter"),
    (601, 102, "TRB-450", "Turbocharger gasket set"),
    (602, 102, "AXL-120", "Wheel hub bearing"),
    (701, 103, "INJ-900", "Fuel injector nozzle"),
    (702, 103, "ALT-150", "Alternator, 24V"),
]

# (product_supplier_id, customer_id, product_id, supplier_id, is_preferred, lead_time_days)
# Supplier 8001 must stay the only supplier for product 501: Scenario 01 depends on it.
PRODUCT_SUPPLIERS = [
    (1, 101, 501, 8001, True, 7),
    (2, 101, 502, 8002, True, 10),
    (3, 101, 502, 8003, False, 14),
    (4, 101, 503, 8003, True, 5),
    (5, 102, 601, 8101, True, 12),
    (6, 102, 602, 8102, True, 9),
    (7, 103, 701, 8201, True, 8),
    (8, 103, 702, 8202, True, 6),
]

# (rule_id, customer_id, product_id, warehouse_id, stock_qty, forecast_qty, safety_stock_qty)
# Each line becomes an inventory row, a current-month forecast, a replenishment rule and demand history.
# The first line is the Scenario 01 case: 80 + 10 - 20 = 70.
STOCK_PLAN = [
    (1, 101, 501, 1, 20, 80, 10),
    (2, 101, 501, 2, 120, 60, 10),
    (3, 101, 502, 1, 15, 40, 5),
    (4, 101, 503, 2, 200, 150, 20),
    (5, 102, 601, 3, 25, 50, 10),
    (6, 102, 601, 4, 90, 45, 10),
    (7, 102, 602, 3, 60, 70, 15),
    (8, 103, 701, 5, 30, 55, 10),
    (9, 103, 702, 5, 100, 40, 10),
    (10, 103, 702, 6, 12, 35, 5),
]

DEMAND_HISTORY_MONTHS = 6
# Fixed ups and downs around the forecast, so history looks real but is identical on every reset.
DEMAND_VARIATION = [-6, 4, -3, 5, -2, 2]


def subtract_months(month_start: date, months: int) -> date:
    month_index = month_start.year * 12 + (month_start.month - 1) - months
    return date(month_index // 12, month_index % 12 + 1, 1)


def build_reference_rows() -> list[SQLModel]:
    rows: list[SQLModel] = []
    for customer_id, customer_code, customer_name, timezone in CUSTOMERS:
        rows.append(Customer(customer_id=customer_id, customer_code=customer_code, customer_name=customer_name))
        rows.append(CustomerSettings(customer_id=customer_id, replenishment_enabled=True, timezone=timezone))
    for warehouse_id, customer_id, code, name, city, region in WAREHOUSES:
        rows.append(
            Warehouse(
                warehouse_id=warehouse_id,
                customer_id=customer_id,
                warehouse_code=code,
                warehouse_name=name,
                city=city,
                region=region,
            )
        )
    for supplier_id, customer_id, code, name, region in SUPPLIERS:
        rows.append(
            Supplier(
                supplier_id=supplier_id,
                customer_id=customer_id,
                supplier_code=code,
                supplier_name=name,
                region=region,
            )
        )
    for product_id, customer_id, part_number, description in PRODUCTS:
        rows.append(
            Product(product_id=product_id, customer_id=customer_id, part_number=part_number, description=description)
        )
    for product_supplier_id, customer_id, product_id, supplier_id, is_preferred, lead_time_days in PRODUCT_SUPPLIERS:
        rows.append(
            ProductSupplier(
                product_supplier_id=product_supplier_id,
                customer_id=customer_id,
                product_id=product_id,
                supplier_id=supplier_id,
                is_active=True,
                is_preferred=is_preferred,
                lead_time_days=lead_time_days,
            )
        )
    return rows


def build_stock_rows(current_month: date) -> list[SQLModel]:
    rows: list[SQLModel] = []
    for rule_id, customer_id, product_id, warehouse_id, stock_qty, forecast_qty, safety_stock_qty in STOCK_PLAN:
        location = {"customer_id": customer_id, "product_id": product_id, "warehouse_id": warehouse_id}
        rows.append(Inventory(**location, stock_qty=stock_qty))
        rows.append(DemandForecast(**location, forecast_period=current_month, forecast_qty=forecast_qty))
        rows.append(ReplenishmentRule(rule_id=rule_id, **location, safety_stock_qty=safety_stock_qty, enabled=True))
        for months_ago, variation in zip(range(DEMAND_HISTORY_MONTHS, 0, -1), DEMAND_VARIATION):
            rows.append(
                DemandHistory(
                    **location,
                    period_start=subtract_months(current_month, months_ago),
                    demand_qty=forecast_qty + variation,
                )
            )
    return rows


def build_history_rows(now: datetime) -> list[SQLModel]:
    """Older, harmless deployments and config changes, so the agents have to filter instead of finding one row."""
    return [
        Deployment(
            service_name="ReplenishmentService",
            version="2.3.1",
            previous_version="2.3.0",
            environment="production",
            deployed_at=now - timedelta(days=14),
            deployed_by="ci-pipeline",
            status=DeploymentStatus.SUCCESS,
            change_summary="Improved forecast lookup performance",
        ),
        Deployment(
            service_name="InventoryService",
            version="1.8.0",
            previous_version="1.7.2",
            environment="production",
            deployed_at=now - timedelta(days=10),
            deployed_by="ci-pipeline",
            status=DeploymentStatus.SUCCESS,
            change_summary="Added stock adjustment audit fields",
        ),
        ConfigurationChange(
            customer_id=101,
            entity_type=EntityType.PRODUCT_SUPPLIER,
            entity_id=4,
            field_name="lead_time_days",
            old_value="6",
            new_value="5",
            change_source=ChangeSource.IMPORT,
            changed_by="atlas_supplier_config.csv",
            changed_at=now - timedelta(days=21),
        ),
        ConfigurationChange(
            customer_id=102,
            entity_type=EntityType.REPLENISHMENT_RULE,
            entity_id=7,
            field_name="safety_stock_qty",
            old_value="10",
            new_value="15",
            change_source=ChangeSource.USER,
            changed_by="planner@novatrucks.example",
            changed_at=now - timedelta(days=20),
        ),
    ]


def build_seed_rows(now: datetime) -> list[SQLModel]:
    current_month = now.date().replace(day=1)
    return build_reference_rows() + build_stock_rows(current_month) + build_history_rows(now)


def seed_database(session: Session, now: datetime) -> None:
    seed_rows = build_seed_rows(now)
    # The models have no relationship() attributes, so SQLAlchemy does not know parents must be inserted first.
    # sorted_tables lists tables in foreign-key order, so flushing one table at a time keeps every insert valid.
    for table in SQLModel.metadata.sorted_tables:
        session.add_all([row for row in seed_rows if row.__table__ is table])
        session.flush()
    session.commit()
