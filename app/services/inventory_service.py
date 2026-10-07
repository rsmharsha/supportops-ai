from sqlmodel import Session, select

from app.models.business import Inventory


def get_inventory(session: Session, customer_id: int, product_id: int, warehouse_id: int) -> Inventory | None:
    statement = select(Inventory).where(
        Inventory.customer_id == customer_id,
        Inventory.product_id == product_id,
        Inventory.warehouse_id == warehouse_id,
    )
    return session.exec(statement).one_or_none()
