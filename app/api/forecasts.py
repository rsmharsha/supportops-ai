from datetime import date

from fastapi import APIRouter

from app.api.dependencies import CustomerDep, SessionDep
from app.models.business import DemandForecast
from app.models.common import utc_now
from app.services.forecast_service import list_forecasts, month_start

router = APIRouter(prefix="/customers/{customer_id}", tags=["forecasts"])


@router.get("/forecasts")
def read_forecasts(
    customer: CustomerDep, session: SessionDep, forecast_period: date | None = None
) -> list[DemandForecast]:
    """Forecasts for one month. Defaults to the current UTC month, the one replenishment uses."""
    period = forecast_period or month_start(utc_now())
    return list_forecasts(session, customer.customer_id, period)
