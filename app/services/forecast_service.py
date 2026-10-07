from datetime import date, datetime

from sqlmodel import Session, select

from app.models.business import DemandForecast


def month_start(moment: datetime) -> date:
    """First day of the month that an aware UTC datetime falls in, used as forecast_period."""
    return moment.date().replace(day=1)


def get_forecast(
    session: Session, customer_id: int, product_id: int, warehouse_id: int, forecast_period: date
) -> DemandForecast | None:
    statement = select(DemandForecast).where(
        DemandForecast.customer_id == customer_id,
        DemandForecast.product_id == product_id,
        DemandForecast.warehouse_id == warehouse_id,
        DemandForecast.forecast_period == forecast_period,
    )
    return session.exec(statement).one_or_none()


def list_forecasts(session: Session, customer_id: int, forecast_period: date) -> list[DemandForecast]:
    statement = (
        select(DemandForecast)
        .where(DemandForecast.customer_id == customer_id, DemandForecast.forecast_period == forecast_period)
        .order_by(DemandForecast.product_id, DemandForecast.warehouse_id)
    )
    return list(session.exec(statement).all())
