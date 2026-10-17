"""The investigation and knowledge tools wrapped for the Agents SDK.

Each wrapper takes the customer from the run context, so no tool lets the model choose a customer_id,
and returns JSON text, because the SDK would otherwise hand the model a Python repr.
"""

from datetime import datetime
from functools import partial
from typing import Literal

from agents import RunContextWrapper, function_tool
from pydantic import BaseModel, TypeAdapter
from sqlmodel import Session

from app.models.configuration import EntityType
from app.services.replenishment_service import ReplenishmentCode
from support_agents.common import InvestigationContext
from tools import configuration_tools, database_tools, deployment_tools, knowledge_tools, log_tools
from tools.common import ToolError

GENERIC_TOOL_FAILURE = "The tool failed because of an internal error. Do not call it again with the same arguments."


def describe_tool_error(ctx: RunContextWrapper, error: Exception) -> str:
    # ToolError messages are written for the agent and never reveal other tenants. Anything else could expose
    # database internals, so the agent only learns that the call failed.
    if isinstance(error, ToolError):
        return str(error)
    return GENERIC_TOOL_FAILURE


agent_tool = partial(function_tool, failure_error_function=describe_tool_error)


def to_json(result: BaseModel | list) -> str:
    if isinstance(result, BaseModel):
        return result.model_dump_json()
    return TypeAdapter(list).dump_json(result).decode()


@agent_tool
def find_product(ctx: RunContextWrapper[InvestigationContext], part_number: str) -> str:
    """Look up a product by its part number, for example "BRK-102". Not case sensitive.

    Args:
        part_number: The part number as written in the ticket.
    """
    with Session(ctx.context.engine) as session:
        return to_json(database_tools.find_product(session, ctx.context.customer_id, part_number))


@agent_tool
def find_warehouse(ctx: RunContextWrapper[InvestigationContext], name: str) -> str:
    """Find warehouses whose name, code or city contains the text, for example "Bengaluru".

    Args:
        name: Part of the warehouse name, code or city.
    """
    with Session(ctx.context.engine) as session:
        return to_json(database_tools.find_warehouse(session, ctx.context.customer_id, name))


@agent_tool
def get_replenishment_snapshot(ctx: RunContextWrapper[InvestigationContext], product_id: int, warehouse_id: int) -> str:
    """Stock, current-month forecast, safety stock, rule status and existing recommendations for one product at one
    warehouse, plus the quantity the replenishment formula gives. Contains no supplier information.

    Args:
        product_id: The product to check.
        warehouse_id: The warehouse to check.
    """
    with Session(ctx.context.engine) as session:
        snapshot = database_tools.get_replenishment_snapshot(session, ctx.context.customer_id, product_id, warehouse_id)
        return to_json(snapshot)


@agent_tool
def get_demand_history(ctx: RunContextWrapper[InvestigationContext], product_id: int, warehouse_id: int) -> str:
    """Monthly demand for one product at one warehouse, oldest month first.

    Args:
        product_id: The product to check.
        warehouse_id: The warehouse to check.
    """
    with Session(ctx.context.engine) as session:
        return to_json(database_tools.get_demand_history(session, ctx.context.customer_id, product_id, warehouse_id))


@agent_tool
def search_logs(
    ctx: RunContextWrapper[InvestigationContext],
    code: ReplenishmentCode | None,
    product_id: int | None,
    warehouse_id: int | None,
    level: Literal["INFO", "WARN"] | None,
    since: datetime | None,
    limit: int,
) -> str:
    """Search the application log. Returns the most recent matching lines, oldest first. Pass null for any filter
    you do not need.

    Args:
        code: Only lines with this code, or null for every code.
        product_id: Only lines about this product.
        warehouse_id: Only lines about this warehouse.
        level: Only INFO or only WARN lines.
        since: Only lines at or after this UTC time.
        limit: Maximum number of lines, between 1 and 50.
    """
    entries = log_tools.search_logs(
        ctx.context.customer_id,
        code=code.value if code else None,
        product_id=product_id,
        warehouse_id=warehouse_id,
        level=level,
        since=since,
        limit=min(limit, 50),
        log_file=ctx.context.log_file,
    )
    return to_json(entries)


@agent_tool
def summarize_product_skips(ctx: RunContextWrapper[InvestigationContext], product_id: int) -> str:
    """For every warehouse where a product appears in the log: its latest code, whether it is skipped there now,
    the suppliers named, and when a recommendation was last generated. Use this for the complete list of affected
    warehouses.

    Args:
        product_id: The product to check.
    """
    statuses = log_tools.summarize_product_skips(ctx.context.customer_id, product_id, log_file=ctx.context.log_file)
    return to_json(statuses)


@agent_tool
def get_run_log(ctx: RunContextWrapper[InvestigationContext], run_id: str) -> str:
    """Every log line of one replenishment run, from RUN_STARTED to RUN_COMPLETED.

    Args:
        run_id: The run_id from a log line.
    """
    return to_json(log_tools.get_run_log(ctx.context.customer_id, run_id, log_file=ctx.context.log_file))


@agent_tool
def get_supplier_mappings(ctx: RunContextWrapper[InvestigationContext], product_id: int) -> str:
    """Every supplier mapped to a product, active or not. Only active suppliers are eligible for replenishment.

    Args:
        product_id: The product to check.
    """
    with Session(ctx.context.engine) as session:
        return to_json(configuration_tools.get_supplier_mappings(session, ctx.context.customer_id, product_id))


@agent_tool
def get_configuration_changes(
    ctx: RunContextWrapper[InvestigationContext], since: datetime | None, entity_type: EntityType | None, limit: int
) -> str:
    """The customer's configuration change history, oldest first, with each change linked to its product, supplier
    or warehouse. Pass null for any filter you do not need.

    Args:
        since: Only changes at or after this UTC time.
        entity_type: Only changes of this kind.
        limit: Maximum number of changes, between 1 and 50.
    """
    with Session(ctx.context.engine) as session:
        changes = configuration_tools.get_configuration_changes(
            session, ctx.context.customer_id, since=since, entity_type=entity_type, limit=min(limit, 50)
        )
        return to_json(changes)


@agent_tool
def get_customer_settings(ctx: RunContextWrapper[InvestigationContext]) -> str:
    """Whether replenishment is switched on for the customer, and the customer's display time zone."""
    with Session(ctx.context.engine) as session:
        return to_json(configuration_tools.get_customer_settings(session, ctx.context.customer_id))


@agent_tool
def list_deployments(
    ctx: RunContextWrapper[InvestigationContext], service_name: str | None, since: datetime | None
) -> str:
    """Deployments of Syncora services, oldest first. Deployments are platform-wide: each applies to every customer.

    Args:
        service_name: Only this service, for example ReplenishmentService.
        since: Only deployments at or after this UTC time.
    """
    with Session(ctx.context.engine) as session:
        return to_json(
            deployment_tools.list_deployments(session, ctx.context.customer_id, service_name=service_name, since=since)
        )


@agent_tool
def search_knowledge(
    ctx: RunContextWrapper[InvestigationContext],
    query: str,
    doc_type: Literal["internal_doc", "past_incident"] | None,
    top_k: int,
) -> str:
    """Search Syncora's internal docs and past incidents by meaning. Each past incident says whether it happened to
    the same customer; incidents of other customers may guide the investigation but must never be named to anyone.

    Args:
        query: What you want to know, in plain words.
        doc_type: internal_doc for documentation, past_incident for earlier incidents, or null for both.
        top_k: Number of results, between 1 and 10.
    """
    hits = knowledge_tools.search_knowledge(
        ctx.context.customer_id,
        query,
        top_k=min(top_k, 10),
        doc_type=doc_type,
        exclude_incident_uid=ctx.context.incident_uid,
    )
    return to_json(hits)
