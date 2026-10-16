from datetime import datetime
from enum import StrEnum
from typing import Literal

from sqlalchemy import JSON, Enum, Text
from sqlmodel import Field, SQLModel

from app.models.common import utc_now


class DeploymentStatus(StrEnum):
    SUCCESS = "SUCCESS"
    FAILED = "FAILED"
    ROLLED_BACK = "ROLLED_BACK"


class TicketStatus(StrEnum):
    OPEN = "OPEN"
    IN_PROGRESS = "IN_PROGRESS"
    RESOLVED = "RESOLVED"
    CLOSED = "CLOSED"


class IncidentStatus(StrEnum):
    INVESTIGATING = "INVESTIGATING"
    AWAITING_APPROVAL = "AWAITING_APPROVAL"
    REMEDIATING = "REMEDIATING"
    RESOLVED = "RESOLVED"
    REOPENED = "REOPENED"
    REJECTED = "REJECTED"
    # Triage, the RCA or the remediation proposal failed. Kept as a record; not active, so the ticket can be
    # investigated again.
    INVESTIGATION_FAILED = "INVESTIGATION_FAILED"
    # The root cause cannot be fixed with an allowed automatic action, so a human now owns the incident.
    NEEDS_MANUAL_ACTION = "NEEDS_MANUAL_ACTION"


class ActionType(StrEnum):
    REMEDIATION = "REMEDIATION"
    VALIDATION = "VALIDATION"


class ApprovalStatus(StrEnum):
    PENDING = "PENDING"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    NOT_REQUIRED = "NOT_REQUIRED"


class ExecutionStatus(StrEnum):
    NOT_STARTED = "NOT_STARTED"
    SUCCESS = "SUCCESS"
    FAILED = "FAILED"


# The Syncora services that appear in deployments.service_name. Agents must use exactly these names.
ServiceName = Literal["ReplenishmentService", "InventoryService"]


class Deployment(SQLModel, table=True):
    """Platform-wide, so no customer_id: one deployment affects every tenant."""

    __tablename__ = "deployments"

    deployment_id: int | None = Field(default=None, primary_key=True)
    service_name: str = Field(max_length=100)
    version: str = Field(max_length=20)
    # Empty for the first deployment of a service.
    previous_version: str | None = Field(default=None, max_length=20)
    environment: str = Field(max_length=20)
    deployed_at: datetime
    deployed_by: str = Field(max_length=100)
    status: DeploymentStatus = Field(sa_type=Enum(DeploymentStatus, native_enum=False, length=20))
    change_summary: str = Field(max_length=255)


class SupportTicket(SQLModel, table=True):
    """Only what the customer wrote. Triage results are stored on the incident."""

    __tablename__ = "support_tickets"

    ticket_id: str = Field(primary_key=True, max_length=20)
    customer_id: int = Field(foreign_key="customers.customer_id", index=True)
    subject: str = Field(max_length=200)
    description: str = Field(sa_type=Text)
    status: TicketStatus = Field(default=TicketStatus.OPEN, sa_type=Enum(TicketStatus, native_enum=False, length=20))
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now, sa_column_kwargs={"onupdate": utc_now})


class Incident(SQLModel, table=True):
    __tablename__ = "incidents"

    incident_id: int | None = Field(default=None, primary_key=True)
    incident_number: str = Field(max_length=20, unique=True)
    ticket_id: str = Field(foreign_key="support_tickets.ticket_id", max_length=20)
    customer_id: int = Field(foreign_key="customers.customer_id", index=True)
    status: IncidentStatus = Field(
        default=IncidentStatus.INVESTIGATING, sa_type=Enum(IncidentStatus, native_enum=False, length=30)
    )
    category: str | None = Field(default=None, max_length=50)
    severity: str | None = Field(default=None, max_length=20)
    affected_service: str | None = Field(default=None, max_length=100)
    root_cause: str | None = Field(default=None, sa_type=Text)
    customer_reply: str | None = Field(default=None, sa_type=Text)
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now, sa_column_kwargs={"onupdate": utc_now})
    resolved_at: datetime | None = None


class IncidentEvidence(SQLModel, table=True):
    __tablename__ = "incident_evidence"

    evidence_id: int | None = Field(default=None, primary_key=True)
    incident_id: int = Field(foreign_key="incidents.incident_id")
    # An agent such as "log_agent", or "validation" for the plain-Python check after a fix.
    source: str = Field(max_length=50)
    summary: str = Field(sa_type=Text)
    # Exact log lines or query result the finding is based on.
    raw_excerpt: str | None = Field(default=None, sa_type=Text)
    # The full structured output, so the RCA can be traced back to exactly what was found.
    details: dict = Field(default_factory=dict, sa_type=JSON)
    created_at: datetime = Field(default_factory=utc_now)


class IncidentAction(SQLModel, table=True):
    __tablename__ = "incident_actions"

    action_id: int | None = Field(default=None, primary_key=True)
    incident_id: int = Field(foreign_key="incidents.incident_id")
    action_type: ActionType = Field(sa_type=Enum(ActionType, native_enum=False, length=20))
    description: str = Field(sa_type=Text)
    parameters: dict = Field(default_factory=dict, sa_type=JSON)
    # Empty for VALIDATION actions, which change nothing.
    risk_level: str | None = Field(default=None, max_length=20)
    verification_plan: list[str] = Field(default_factory=list, sa_type=JSON)
    approval_status: ApprovalStatus = Field(
        default=ApprovalStatus.PENDING, sa_type=Enum(ApprovalStatus, native_enum=False, length=20)
    )
    decided_by: str | None = Field(default=None, max_length=100)
    decided_at: datetime | None = None
    decision_note: str | None = Field(default=None, sa_type=Text)
    # True when the root cause was the customer's own change: approving then needs their confirmation on record.
    requires_customer_confirmation: bool = False
    customer_confirmed: bool | None = None
    customer_confirmation_note: str | None = Field(default=None, sa_type=Text)
    execution_status: ExecutionStatus = Field(
        default=ExecutionStatus.NOT_STARTED, sa_type=Enum(ExecutionStatus, native_enum=False, length=20)
    )
    execution_result: str | None = Field(default=None, sa_type=Text)
    executed_at: datetime | None = None
    created_at: datetime = Field(default_factory=utc_now)
