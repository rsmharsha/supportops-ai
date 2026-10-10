from datetime import datetime

from pydantic import BaseModel
from sqlmodel import Session, select

from app.models.business import Supplier
from app.models.configuration import (
    ChangeSource,
    ConfigurationChange,
    CustomerSettings,
    EntityType,
    ProductSupplier,
    ReplenishmentRule,
)
from tools.common import ToolError, as_utc, require_customer, require_product


class SupplierMapping(BaseModel):
    product_supplier_id: int
    supplier_id: int
    supplier_code: str
    supplier_name: str
    is_active: bool
    is_preferred: bool
    lead_time_days: int


class ConfigurationChangeEntry(BaseModel):
    change_id: int
    changed_at: datetime
    entity_type: EntityType
    entity_id: int
    field_name: str
    old_value: str | None
    new_value: str | None
    change_source: ChangeSource
    changed_by: str
    # What entity_id points at, so the change can be read without another lookup.
    product_id: int | None = None
    supplier_id: int | None = None
    warehouse_id: int | None = None


class CustomerSettingsInfo(BaseModel):
    customer_id: int
    customer_name: str
    replenishment_enabled: bool
    timezone: str


def get_supplier_mappings(session: Session, customer_id: int, product_id: int) -> list[SupplierMapping]:
    """Every supplier mapped to a product, active or not. Only active suppliers are eligible for replenishment."""
    require_product(session, customer_id, product_id)
    statement = (
        select(ProductSupplier, Supplier)
        .join(Supplier, ProductSupplier.supplier_id == Supplier.supplier_id)
        .where(ProductSupplier.customer_id == customer_id, ProductSupplier.product_id == product_id)
        .order_by(ProductSupplier.supplier_id)
    )
    return [
        SupplierMapping(
            product_supplier_id=link.product_supplier_id,
            supplier_id=supplier.supplier_id,
            supplier_code=supplier.supplier_code,
            supplier_name=supplier.supplier_name,
            is_active=link.is_active,
            is_preferred=link.is_preferred,
            lead_time_days=link.lead_time_days,
        )
        for link, supplier in session.exec(statement).all()
    ]


def get_configuration_changes(
    session: Session,
    customer_id: int,
    since: datetime | None = None,
    entity_type: EntityType | None = None,
    limit: int = 50,
) -> list[ConfigurationChangeEntry]:
    """The customer's configuration change history, oldest first. `since` is UTC."""
    require_customer(session, customer_id)
    if limit < 1:
        raise ToolError("limit must be at least 1")
    statement = select(ConfigurationChange).where(ConfigurationChange.customer_id == customer_id)
    if since is not None:
        statement = statement.where(ConfigurationChange.changed_at >= as_utc(since))
    if entity_type is not None:
        statement = statement.where(ConfigurationChange.entity_type == entity_type)
    statement = statement.order_by(ConfigurationChange.changed_at, ConfigurationChange.change_id)
    changes = session.exec(statement).all()[-limit:]
    return [describe_change(session, change) for change in changes]


def describe_change(session: Session, change: ConfigurationChange) -> ConfigurationChangeEntry:
    entry = ConfigurationChangeEntry(**change.model_dump())
    if change.entity_type == EntityType.PRODUCT_SUPPLIER:
        link = session.get(ProductSupplier, change.entity_id)
        if link is not None and link.customer_id == change.customer_id:
            entry.product_id, entry.supplier_id = link.product_id, link.supplier_id
    elif change.entity_type == EntityType.REPLENISHMENT_RULE:
        rule = session.get(ReplenishmentRule, change.entity_id)
        if rule is not None and rule.customer_id == change.customer_id:
            entry.product_id, entry.warehouse_id = rule.product_id, rule.warehouse_id
    return entry


def get_customer_settings(session: Session, customer_id: int) -> CustomerSettingsInfo:
    """Whether replenishment is switched on for the customer, and their display time zone."""
    customer = require_customer(session, customer_id)
    settings = session.get(CustomerSettings, customer_id)
    if settings is None:
        raise ToolError(f"Customer {customer_id} has no settings")
    return CustomerSettingsInfo(
        customer_id=customer_id,
        customer_name=customer.customer_name,
        replenishment_enabled=settings.replenishment_enabled,
        timezone=settings.timezone,
    )
