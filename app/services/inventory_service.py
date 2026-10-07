from sqlmodel import Session, select

from app.models.business import Inventory


def get_inventory(session: Session, customer_id: int, product_id: int, warehouse_id: int) -> Inventory | None:
    statement = select(Inventory).where(
        Inventory.customer_id == customer_id,
        Inventory.product_id == product_id,
        Inventory.warehouse_id == warehouse_id,
    )
    return session.exec(statement).one_or_none()


def list_inventory(
    session: Session, customer_id: int, product_id: int | None = None, warehouse_id: int | None = None
) -> list[Inventory]:
    statement = select(Inventory).where(Inventory.customer_id == customer_id)
    if product_id is not None:
        statement = statement.where(Inventory.product_id == product_id)
    if warehouse_id is not None:
        statement = statement.where(Inventory.warehouse_id == warehouse_id)
    statement = statement.order_by(Inventory.product_id, Inventory.warehouse_id)
    return list(session.exec(statement).all())
