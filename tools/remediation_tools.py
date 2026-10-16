"""The only tools that change customer data. They run only after a human has approved the action."""

from pydantic import BaseModel
from sqlmodel import Session, select

from app.models.common import utc_now
from app.models.configuration import ChangeSource, ConfigurationChange, EntityType, ProductSupplier
from tools.common import ToolError, require_product, require_supplier


# Change sources that mean the customer made the change themselves, rather than Syncora.
CUSTOMER_CHANGE_SOURCES = (ChangeSource.IMPORT, ChangeSource.USER)


class RemediationResult(BaseModel):
    changed: bool
    product_supplier_id: int
    change_id: int | None
    message: str


def find_supplier_mapping(session: Session, customer_id: int, product_id: int, supplier_id: int) -> ProductSupplier:
    """The product-supplier mapping, after checking both the product and the supplier belong to the customer."""
    require_product(session, customer_id, product_id)
    require_supplier(session, customer_id, supplier_id)
    statement = select(ProductSupplier).where(
        ProductSupplier.customer_id == customer_id,
        ProductSupplier.product_id == product_id,
        ProductSupplier.supplier_id == supplier_id,
    )
    mapping = session.exec(statement).one_or_none()
    if mapping is None:
        raise ToolError(f"Supplier {supplier_id} is not mapped to product {product_id} for customer {customer_id}")
    return mapping


def find_deactivating_change(
    session: Session, customer_id: int, product_supplier_id: int
) -> ConfigurationChange | None:
    """The latest change that switched this supplier mapping off. Read-only: who changed it is a recorded fact."""
    statement = (
        select(ConfigurationChange)
        .where(
            ConfigurationChange.customer_id == customer_id,
            ConfigurationChange.entity_type == EntityType.PRODUCT_SUPPLIER,
            ConfigurationChange.entity_id == product_supplier_id,
            ConfigurationChange.field_name == "is_active",
            ConfigurationChange.new_value == "0",
        )
        .order_by(ConfigurationChange.changed_at.desc())
    )
    return session.exec(statement).first()


def reactivate_supplier_mapping(
    session: Session, customer_id: int, product_id: int, supplier_id: int, approved_by: str, incident_number: str
) -> RemediationResult:
    """Set an inactive supplier mapping back to active and record the change. The caller commits."""
    mapping = find_supplier_mapping(session, customer_id, product_id, supplier_id)
    if mapping.is_active:
        # Someone fixed it already. Changing nothing keeps the audit trail honest.
        return RemediationResult(
            changed=False,
            product_supplier_id=mapping.product_supplier_id,
            change_id=None,
            message="Mapping already active, no change made",
        )

    mapping.is_active = True
    change = ConfigurationChange(
        customer_id=customer_id,
        entity_type=EntityType.PRODUCT_SUPPLIER,
        entity_id=mapping.product_supplier_id,
        field_name="is_active",
        old_value="0",
        new_value="1",
        change_source=ChangeSource.ADMIN,
        changed_by=f"{approved_by} via SupportOps AI {incident_number}",
        changed_at=utc_now(),
    )
    session.add(change)
    # Flush to get the change_id now; the caller still decides when to commit.
    session.flush()
    return RemediationResult(
        changed=True,
        product_supplier_id=mapping.product_supplier_id,
        change_id=change.change_id,
        message=(
            f"Reactivated supplier {supplier_id} for product {product_id} "
            f"(configuration change {change.change_id})"
        ),
    )
