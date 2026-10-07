from fastapi import APIRouter

from app.api.dependencies import CustomerDep, SessionDep, check_product_belongs_to_customer
from app.models.configuration import ProductSupplier
from app.services.supplier_service import get_supplier_links

router = APIRouter(prefix="/customers/{customer_id}", tags=["suppliers"])


@router.get("/products/{product_id}/suppliers")
def read_product_suppliers(product_id: int, customer: CustomerDep, session: SessionDep) -> list[ProductSupplier]:
    """Every supplier mapped to the product, active or not."""
    check_product_belongs_to_customer(session, customer.customer_id, product_id)
    return get_supplier_links(session, customer.customer_id, product_id)
