from collections.abc import Iterator
from typing import Annotated

from fastapi import Depends, HTTPException
from sqlmodel import Session

from app.database.engine import get_engine
from app.models.business import Customer, Product, Warehouse


def get_session() -> Iterator[Session]:
    """One session per request, closed when the request ends."""
    with Session(get_engine()) as session:
        yield session


SessionDep = Annotated[Session, Depends(get_session)]


def get_customer_or_404(customer_id: int, session: SessionDep) -> Customer:
    customer = session.get(Customer, customer_id)
    if customer is None:
        raise HTTPException(status_code=404, detail=f"Customer {customer_id} not found")
    return customer


CustomerDep = Annotated[Customer, Depends(get_customer_or_404)]


# Another customer's product or warehouse gets the same 404 as a missing one, so tenants cannot probe each other's IDs.
def check_product_belongs_to_customer(session: Session, customer_id: int, product_id: int) -> None:
    product = session.get(Product, product_id)
    if product is None or product.customer_id != customer_id:
        raise HTTPException(status_code=404, detail=f"Product {product_id} not found for customer {customer_id}")


def check_warehouse_belongs_to_customer(session: Session, customer_id: int, warehouse_id: int) -> None:
    warehouse = session.get(Warehouse, warehouse_id)
    if warehouse is None or warehouse.customer_id != customer_id:
        raise HTTPException(status_code=404, detail=f"Warehouse {warehouse_id} not found for customer {customer_id}")
