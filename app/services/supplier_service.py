from sqlmodel import Session, select

from app.models.configuration import ProductSupplier


def get_supplier_links(session: Session, customer_id: int, product_id: int) -> list[ProductSupplier]:
    """Every supplier mapped to the product, active or not."""
    statement = (
        select(ProductSupplier)
        .where(ProductSupplier.customer_id == customer_id, ProductSupplier.product_id == product_id)
        .order_by(ProductSupplier.supplier_id)
    )
    return list(session.exec(statement).all())


def choose_supplier(supplier_links: list[ProductSupplier]) -> ProductSupplier | None:
    """Pick the active supplier to order from: preferred first, then shortest lead time. None if none is active."""
    active_links = [link for link in supplier_links if link.is_active]
    if not active_links:
        return None
    # supplier_id breaks any remaining tie, so the same data always gives the same supplier.
    return min(active_links, key=lambda link: (not link.is_preferred, link.lead_time_days, link.supplier_id))
