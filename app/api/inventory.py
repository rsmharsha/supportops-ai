from fastapi import APIRouter

from app.api.dependencies import CustomerDep, SessionDep
from app.models.business import Inventory
from app.services.inventory_service import list_inventory

router = APIRouter(prefix="/customers/{customer_id}", tags=["inventory"])


@router.get("/inventory")
def read_inventory(
    customer: CustomerDep, session: SessionDep, product_id: int | None = None, warehouse_id: int | None = None
) -> list[Inventory]:
    return list_inventory(session, customer.customer_id, product_id, warehouse_id)
