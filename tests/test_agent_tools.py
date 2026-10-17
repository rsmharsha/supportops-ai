"""The SDK tool wrappers, called the way the Agents SDK calls them. No LLM is involved."""

import asyncio
import json

from agents.tool_context import ToolContext

from support_agents import agent_tools
from support_agents.agent_tools import (
    GENERIC_TOOL_FAILURE,
    find_product,
    get_configuration_changes,
    get_demand_history,
    get_replenishment_snapshot,
    get_run_log,
    get_supplier_mappings,
    list_deployments,
    search_logs,
)
from support_agents.common import InvestigationContext

ALL_TOOLS = [
    agent_tools.find_product,
    agent_tools.find_warehouse,
    agent_tools.get_replenishment_snapshot,
    agent_tools.get_demand_history,
    agent_tools.search_logs,
    agent_tools.summarize_product_skips,
    agent_tools.get_run_log,
    agent_tools.get_supplier_mappings,
    agent_tools.get_configuration_changes,
    agent_tools.get_customer_settings,
    agent_tools.list_deployments,
    agent_tools.search_knowledge,
]


def call_tool(tool, context: InvestigationContext, **arguments) -> str:
    arguments_json = json.dumps(arguments)
    tool_context = ToolContext(
        context=context, tool_name=tool.name, tool_call_id="test-call", tool_arguments=arguments_json
    )
    return asyncio.run(tool.on_invoke_tool(tool_context, arguments_json))


def make_context(incident, customer_id: int = 101) -> InvestigationContext:
    return InvestigationContext(customer_id=customer_id, engine=incident.engine, log_file=incident.log_file)


def test_no_tool_lets_the_model_choose_a_customer():
    for tool in ALL_TOOLS:
        assert "customer_id" not in tool.params_json_schema["properties"], tool.name


def test_log_code_is_limited_to_real_codes():
    # A free-text code let the model send the string "null", which matched nothing.
    schema_text = json.dumps(search_logs.params_json_schema)
    assert "NO_ELIGIBLE_SUPPLIER" in schema_text and "RECOMMENDATION_GENERATED" in schema_text
    assert '"type": "null"' in schema_text


def test_tools_return_json_for_the_context_customer(incident):
    product = json.loads(call_tool(find_product, make_context(incident), part_number="BRK-102"))
    assert product["product_id"] == 501

    snapshot = json.loads(call_tool(get_replenishment_snapshot, make_context(incident), product_id=501, warehouse_id=1))
    assert (snapshot["stock_qty"], snapshot["expected_recommended_qty"], snapshot["recommendations"]) == (20, 70, [])


def test_the_same_call_for_another_customer_finds_nothing(incident):
    result = call_tool(find_product, make_context(incident, customer_id=102), part_number="BRK-102")
    assert result == "No product with part number BRK-102 for customer 102"


def test_tool_error_message_reaches_the_model(incident):
    result = call_tool(get_supplier_mappings, make_context(incident), product_id=601)
    assert result == "Product 601 not found for customer 101"


def test_other_errors_are_hidden_from_the_model(incident, monkeypatch):
    def broken_lookup(*args, **kwargs):
        raise RuntimeError("connection to db-host:3306 refused")

    monkeypatch.setattr(agent_tools.database_tools, "find_product", broken_lookup)
    assert call_tool(find_product, make_context(incident), part_number="BRK-102") == GENERIC_TOOL_FAILURE


def test_search_logs_reads_the_context_log_file(incident):
    result = call_tool(
        search_logs,
        make_context(incident),
        code="NO_ELIGIBLE_SUPPLIER",
        product_id=501,
        warehouse_id=None,
        level=None,
        since=None,
        limit=50,
    )
    assert {line["fields"]["warehouse"] for line in json.loads(result)} == {"1", "2"}


def test_get_run_log_returns_one_whole_run(incident):
    run_id = incident.timeline.failed_run_id
    lines = json.loads(call_tool(get_run_log, make_context(incident), run_id=run_id))

    assert {line["run_id"] for line in lines} == {run_id}
    assert (lines[0]["code"], lines[-1]["code"]) == ("RUN_STARTED", "RUN_COMPLETED")


def test_demand_history_comes_back_oldest_month_first(incident):
    history = json.loads(call_tool(get_demand_history, make_context(incident), product_id=501, warehouse_id=1))

    periods = [point["period_start"] for point in history]
    assert periods and periods == sorted(periods)


def test_configuration_changes_show_the_import(incident):
    result = call_tool(get_configuration_changes, make_context(incident), since=None, entity_type=None, limit=50)

    # The seed data has an older lead time change from the same import file, so pick the deactivation.
    [deactivation] = [change for change in json.loads(result) if change["field_name"] == "is_active"]
    assert (deactivation["old_value"], deactivation["new_value"]) == ("1", "0")
    assert (deactivation["change_source"], deactivation["changed_by"]) == ("IMPORT", "atlas_supplier_config.csv")


def test_deployments_stay_platform_wide(incident):
    result = json.loads(call_tool(list_deployments, make_context(incident), service_name=None, since=None))
    assert result["scope"] == "platform-wide"
    assert result["requested_for_customer_id"] == 101


def test_knowledge_search_excludes_the_incident_in_the_context(incident, monkeypatch):
    received = {}

    def fake_search(customer_id, query, top_k, doc_type, exclude_incident_uid):
        received.update(customer_id=customer_id, exclude_incident_uid=exclude_incident_uid)
        return []

    monkeypatch.setattr(agent_tools.knowledge_tools, "search_knowledge", fake_search)
    context = InvestigationContext(customer_id=101, engine=incident.engine, incident_uid="INC-1001-20261017T085900Z")

    call_tool(agent_tools.search_knowledge, context, query="supplier inactive", doc_type=None, top_k=5)

    assert received == {"customer_id": 101, "exclude_incident_uid": "INC-1001-20261017T085900Z"}
