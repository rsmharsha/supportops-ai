from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict
from sqlmodel import Session, select

from app.models.support import Deployment, DeploymentStatus
from tools.common import as_utc, require_customer

PLATFORM_WIDE_NOTE = (
    "Deployments are platform-wide: each one applies to every customer. This list is not filtered by customer."
)


class DeploymentEntry(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    deployment_id: int
    service_name: str
    version: str
    previous_version: str | None
    environment: str
    deployed_at: datetime
    deployed_by: str
    status: DeploymentStatus
    change_summary: str


class DeploymentList(BaseModel):
    scope: Literal["platform-wide"] = "platform-wide"
    note: str = PLATFORM_WIDE_NOTE
    requested_for_customer_id: int
    deployments: list[DeploymentEntry]


def list_deployments(
    session: Session, customer_id: int, service_name: str | None = None, since: datetime | None = None
) -> DeploymentList:
    """Deployments of Syncora services, oldest first. Platform-wide, not specific to the customer. `since` is UTC."""
    require_customer(session, customer_id)
    statement = select(Deployment)
    if service_name is not None:
        statement = statement.where(Deployment.service_name == service_name)
    if since is not None:
        statement = statement.where(Deployment.deployed_at >= as_utc(since))
    statement = statement.order_by(Deployment.deployed_at)
    return DeploymentList(
        requested_for_customer_id=customer_id,
        deployments=[DeploymentEntry.model_validate(row) for row in session.exec(statement).all()],
    )
