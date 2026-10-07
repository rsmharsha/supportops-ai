from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict, Field

from app.api.dependencies import (
    CustomerDep,
    SessionDep,
    check_product_belongs_to_customer,
    check_warehouse_belongs_to_customer,
)
from app.models.business import RecommendationStatus, ReplenishmentRecommendation
from app.services.replenishment_service import RunSummary, list_recommendations, run_replenishment

router = APIRouter(prefix="/customers/{customer_id}/replenishment", tags=["replenishment"])


class ReplenishmentRunRequest(BaseModel):
    # Without this example, the docs page pre-fills 0 for both IDs, which would plan nothing.
    model_config = ConfigDict(json_schema_extra={"examples": [{}]})

    product_id: int | None = Field(default=None, gt=0)
    warehouse_id: int | None = Field(default=None, gt=0)


@router.post("/runs")
def start_replenishment_run(
    customer: CustomerDep, session: SessionDep, run_request: ReplenishmentRunRequest | None = None
) -> RunSummary:
    """Run replenishment now, for the whole customer or only the given product and/or warehouse."""
    run_request = run_request or ReplenishmentRunRequest()
    # A scope outside this customer would match no rules and silently plan nothing, so reject it instead.
    if run_request.product_id is not None:
        check_product_belongs_to_customer(session, customer.customer_id, run_request.product_id)
    if run_request.warehouse_id is not None:
        check_warehouse_belongs_to_customer(session, customer.customer_id, run_request.warehouse_id)
    summary = run_replenishment(session, customer.customer_id, run_request.product_id, run_request.warehouse_id)
    session.commit()
    return summary


@router.get("/recommendations")
def read_recommendations(
    customer: CustomerDep,
    session: SessionDep,
    product_id: int | None = None,
    warehouse_id: int | None = None,
    status: RecommendationStatus | None = None,
) -> list[ReplenishmentRecommendation]:
    return list_recommendations(session, customer.customer_id, product_id, warehouse_id, status)
