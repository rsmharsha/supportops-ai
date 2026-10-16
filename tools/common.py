from datetime import UTC, datetime

from sqlmodel import Session

from app.models.business import Customer, Product, Supplier, Warehouse


class ToolError(Exception):
    """Raised when a tool cannot answer. The message is shown to the agent, so it never reveals other tenants' data."""


def as_utc(moment: datetime) -> datetime:
    """Every `since` parameter is UTC. A naive datetime is taken to already be UTC."""
    if moment.tzinfo is None:
        return moment.replace(tzinfo=UTC)
    return moment.astimezone(UTC)


def require_customer(session: Session, customer_id: int) -> Customer:
    customer = session.get(Customer, customer_id)
    if customer is None:
        raise ToolError(f"Customer {customer_id} not found")
    return customer


# A product, supplier or warehouse of another customer gets the same message as a missing one, so its owner is
# never revealed.
def require_product(session: Session, customer_id: int, product_id: int) -> Product:
    product = session.get(Product, product_id)
    if product is None or product.customer_id != customer_id:
        raise ToolError(f"Product {product_id} not found for customer {customer_id}")
    return product


def require_supplier(session: Session, customer_id: int, supplier_id: int) -> Supplier:
    supplier = session.get(Supplier, supplier_id)
    if supplier is None or supplier.customer_id != customer_id:
        raise ToolError(f"Supplier {supplier_id} not found for customer {customer_id}")
    return supplier


def require_warehouse(session: Session, customer_id: int, warehouse_id: int) -> Warehouse:
    warehouse = session.get(Warehouse, warehouse_id)
    if warehouse is None or warehouse.customer_id != customer_id:
        raise ToolError(f"Warehouse {warehouse_id} not found for customer {customer_id}")
    return warehouse
