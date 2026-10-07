from datetime import date, datetime
from enum import StrEnum

from sqlalchemy import Enum, UniqueConstraint
from sqlmodel import Field, SQLModel

from app.models.common import utc_now


class ProductStatus(StrEnum):
    ACTIVE = "ACTIVE"
    INACTIVE = "INACTIVE"


class ReasonCode(StrEnum):
    LOW_STOCK = "LOW_STOCK"


class RecommendationStatus(StrEnum):
    GENERATED = "GENERATED"
    APPROVED = "APPROVED"
    ORDERED = "ORDERED"


class Customer(SQLModel, table=True):
    __tablename__ = "customers"

    customer_id: int | None = Field(default=None, primary_key=True)
    customer_code: str = Field(max_length=30, unique=True)
    customer_name: str = Field(max_length=100)
    created_at: datetime = Field(default_factory=utc_now)


class Warehouse(SQLModel, table=True):
    __tablename__ = "warehouses"
    __table_args__ = (UniqueConstraint("customer_id", "warehouse_code", name="uq_warehouses_customer_code"),)

    warehouse_id: int | None = Field(default=None, primary_key=True)
    customer_id: int = Field(foreign_key="customers.customer_id", index=True)
    warehouse_code: str = Field(max_length=30)
    warehouse_name: str = Field(max_length=100)
    city: str = Field(max_length=100)
    region: str = Field(max_length=50)


class Product(SQLModel, table=True):
    __tablename__ = "products"
    __table_args__ = (UniqueConstraint("customer_id", "part_number", name="uq_products_customer_part"),)

    product_id: int | None = Field(default=None, primary_key=True)
    customer_id: int = Field(foreign_key="customers.customer_id", index=True)
    part_number: str = Field(max_length=50)
    description: str = Field(max_length=255)
    status: ProductStatus = Field(
        default=ProductStatus.ACTIVE, sa_type=Enum(ProductStatus, native_enum=False, length=20)
    )


class Supplier(SQLModel, table=True):
    __tablename__ = "suppliers"
    __table_args__ = (UniqueConstraint("customer_id", "supplier_code", name="uq_suppliers_customer_code"),)

    supplier_id: int | None = Field(default=None, primary_key=True)
    customer_id: int = Field(foreign_key="customers.customer_id", index=True)
    supplier_code: str = Field(max_length=30)
    supplier_name: str = Field(max_length=100)
    region: str = Field(max_length=50)


class Inventory(SQLModel, table=True):
    __tablename__ = "inventory"
    __table_args__ = (
        UniqueConstraint("customer_id", "warehouse_id", "product_id", name="uq_inventory_customer_warehouse_product"),
    )

    inventory_id: int | None = Field(default=None, primary_key=True)
    customer_id: int = Field(foreign_key="customers.customer_id", index=True)
    warehouse_id: int = Field(foreign_key="warehouses.warehouse_id")
    product_id: int = Field(foreign_key="products.product_id")
    stock_qty: int
    updated_at: datetime = Field(default_factory=utc_now, sa_column_kwargs={"onupdate": utc_now})


class DemandHistory(SQLModel, table=True):
    __tablename__ = "demand_history"
    __table_args__ = (
        UniqueConstraint(
            "customer_id",
            "product_id",
            "warehouse_id",
            "period_start",
            name="uq_demand_customer_product_warehouse_period",
        ),
    )

    demand_id: int | None = Field(default=None, primary_key=True)
    customer_id: int = Field(foreign_key="customers.customer_id", index=True)
    product_id: int = Field(foreign_key="products.product_id")
    warehouse_id: int = Field(foreign_key="warehouses.warehouse_id")
    period_start: date
    demand_qty: int


class DemandForecast(SQLModel, table=True):
    __tablename__ = "demand_forecasts"
    __table_args__ = (
        UniqueConstraint(
            "customer_id",
            "product_id",
            "warehouse_id",
            "forecast_period",
            name="uq_forecast_customer_product_warehouse_period",
        ),
    )

    forecast_id: int | None = Field(default=None, primary_key=True)
    customer_id: int = Field(foreign_key="customers.customer_id", index=True)
    product_id: int = Field(foreign_key="products.product_id")
    warehouse_id: int = Field(foreign_key="warehouses.warehouse_id")
    # First day of the month the forecast covers.
    forecast_period: date
    forecast_qty: int
    generated_at: datetime = Field(default_factory=utc_now)


class ReplenishmentRecommendation(SQLModel, table=True):
    """Only generated recommendations are stored. Skipped ones are logged to application.log instead."""

    __tablename__ = "replenishment_recommendations"

    recommendation_id: int | None = Field(default=None, primary_key=True)
    customer_id: int = Field(foreign_key="customers.customer_id", index=True)
    product_id: int = Field(foreign_key="products.product_id")
    warehouse_id: int = Field(foreign_key="warehouses.warehouse_id")
    supplier_id: int = Field(foreign_key="suppliers.supplier_id")
    # The inputs are copied onto the row so anyone can see how recommended_qty was calculated.
    forecast_qty: int
    stock_qty: int
    safety_stock_qty: int
    recommended_qty: int
    reason_code: ReasonCode = Field(sa_type=Enum(ReasonCode, native_enum=False, length=30))
    status: RecommendationStatus = Field(
        default=RecommendationStatus.GENERATED, sa_type=Enum(RecommendationStatus, native_enum=False, length=20)
    )
    created_at: datetime = Field(default_factory=utc_now)
