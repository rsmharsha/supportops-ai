from datetime import datetime
from enum import StrEnum

from sqlalchemy import Enum, UniqueConstraint
from sqlmodel import Field, SQLModel

from app.models.common import utc_now


class EntityType(StrEnum):
    PRODUCT_SUPPLIER = "PRODUCT_SUPPLIER"
    REPLENISHMENT_RULE = "REPLENISHMENT_RULE"
    CUSTOMER_SETTINGS = "CUSTOMER_SETTINGS"


class ChangeSource(StrEnum):
    IMPORT = "IMPORT"
    USER = "USER"
    SYSTEM = "SYSTEM"
    ADMIN = "ADMIN"


class CustomerSettings(SQLModel, table=True):
    __tablename__ = "customer_settings"

    customer_id: int = Field(primary_key=True, foreign_key="customers.customer_id")
    replenishment_enabled: bool = True
    # Display only. All stored timestamps are UTC.
    timezone: str = Field(default="UTC", max_length=50)


class ReplenishmentRule(SQLModel, table=True):
    __tablename__ = "replenishment_rules"
    __table_args__ = (
        UniqueConstraint("customer_id", "product_id", "warehouse_id", name="uq_rules_customer_product_warehouse"),
    )

    rule_id: int | None = Field(default=None, primary_key=True)
    customer_id: int = Field(foreign_key="customers.customer_id", index=True)
    product_id: int = Field(foreign_key="products.product_id")
    warehouse_id: int = Field(foreign_key="warehouses.warehouse_id")
    safety_stock_qty: int
    enabled: bool = True


class ProductSupplier(SQLModel, table=True):
    __tablename__ = "product_suppliers"
    __table_args__ = (
        UniqueConstraint(
            "customer_id", "product_id", "supplier_id", name="uq_product_suppliers_customer_product_supplier"
        ),
    )

    product_supplier_id: int | None = Field(default=None, primary_key=True)
    customer_id: int = Field(foreign_key="customers.customer_id", index=True)
    product_id: int = Field(foreign_key="products.product_id")
    supplier_id: int = Field(foreign_key="suppliers.supplier_id")
    is_active: bool = True
    is_preferred: bool = False
    lead_time_days: int


class ConfigurationChange(SQLModel, table=True):
    __tablename__ = "configuration_changes"

    change_id: int | None = Field(default=None, primary_key=True)
    customer_id: int = Field(foreign_key="customers.customer_id", index=True)
    entity_type: EntityType = Field(sa_type=Enum(EntityType, native_enum=False, length=30))
    # Primary key of the changed row in the table named by entity_type, e.g. a product_supplier_id.
    entity_id: int
    field_name: str = Field(max_length=64)
    # Stored as text so one table can record changes to any column type.
    old_value: str | None = Field(default=None, max_length=255)
    new_value: str | None = Field(default=None, max_length=255)
    change_source: ChangeSource = Field(sa_type=Enum(ChangeSource, native_enum=False, length=20))
    changed_by: str = Field(max_length=100)
    changed_at: datetime = Field(default_factory=utc_now)
