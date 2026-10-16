"""Fake agent outputs for workflow tests, so they never call an LLM."""

from support_agents import (
    configuration_agent,
    database_agent,
    deployment_agent,
    knowledge_agent,
    log_agent,
    rca_agent,
    remediation_agent,
    triage_agent,
)
from support_agents.configuration_agent import ConfigurationFindings
from support_agents.database_agent import DatabaseFindings
from support_agents.deployment_agent import DeploymentFindings
from support_agents.knowledge_agent import KnowledgeFindings
from support_agents.log_agent import LogFindings, RunReference
from support_agents.rca_agent import AffectedLocation, RcaResult
from support_agents.remediation_agent import ReactivateSupplierParameters, RemediationProposal
from support_agents.triage_agent import TriageResult


def make_triage(**changes) -> TriageResult:
    values = {
        "summary": "BRK-102 missing at Bengaluru DC.",
        "category": "replenishment",
        "severity": "high",
        "severity_reason": "Low stock.",
        "affected_service": "ReplenishmentService",
        "product_id": 501,
        "part_number": "BRK-102",
        "warehouse_id": 1,
        "warehouse_name": "Bengaluru DC",
        "problem_started_hint": "since this morning",
        "investigations": ["logs", "database", "configuration"],
        "check_deployments": True,
        "check_deployments_reason": "Started this morning.",
    }
    return TriageResult(**(values | changes))


def make_log_findings(last_successful_run=True) -> LogFindings:
    good_run = RunReference(run_id="good1", time_utc="2026-10-13 05:23:22", outcome="RECOMMENDATION_GENERATED qty 70")
    return LogFindings(
        summary="NO_ELIGIBLE_SUPPLIER for 501 after a good run.",
        symptom_codes=["NO_ELIGIBLE_SUPPLIER"],
        affected_locations=[],
        last_successful_run=good_run if last_successful_run else None,
        first_failed_run=None,
        evidence_lines=["line one", "line two"],
    )


def make_rca(locations: list[tuple[int, int, bool]]) -> RcaResult:
    return RcaResult(
        root_cause="Config import deactivated supplier 8001.",
        root_cause_type="configuration_change",
        causal_chain=[],
        confidence="high",
        confidence_reason="Timeline and evidence agree.",
        supporting_evidence=[],
        ruled_out=[],
        affected_locations=[
            AffectedLocation(
                product_id=product, warehouse_id=warehouse, reported_by_customer=reported, added_by_check=False
            )
            for product, warehouse, reported in locations
        ],
        caused_by_customer_change=True,
        open_questions=[],
    )


def make_proposal(**changes) -> RemediationProposal:
    values = {
        "action_type": "reactivate_supplier_mapping",
        "parameters": ReactivateSupplierParameters(product_id=501, supplier_id=8001),
        "description": "Reactivate supplier 8001 for BRK-102 after the customer confirms.",
        "risk_level": "low",
        "risk_reason": "Restores the mapping that worked before the import.",
        "requires_customer_confirmation": True,
        "customer_confirmation_question": "Was removing Deccan Brake Systems in the import intended?",
        "alternative": None,
        "verification_plan": ["Bengaluru DC: recommendation of 70", "Pune DC: no recommendation needed"],
        "expected_outcome": "BRK-102 is recommended again at Bengaluru DC.",
    }
    return RemediationProposal(**(values | changes))


def default_outputs() -> dict:
    """What each fake agent returns unless a test replaces it. An Exception value makes that agent fail."""
    return {
        "triage": make_triage(),
        "log": make_log_findings(),
        "database": DatabaseFindings(
            summary="Inputs valid, no row.",
            product_id=501,
            warehouse_id=1,
            product_status="ACTIVE",
            stock_qty=20,
            forecast_qty=80,
            safety_stock_qty=10,
            rule_enabled=True,
            expected_recommended_qty=70,
            recommendation_exists=False,
            inputs_valid=True,
            forecast_consistent_with_history=True,
            observations=[],
        ),
        "configuration": ConfigurationFindings(
            summary="8001 deactivated by IMPORT.",
            product_id=501,
            replenishment_enabled=True,
            suppliers=[],
            active_supplier_count=0,
            relevant_changes=[],
            customer_made_change=True,
        ),
        "deployment": DeploymentFindings(
            summary="v2.4.0 ruled out.", window_start_utc="2026-10-11 05:23:00", deployments=[]
        ),
        "knowledge": KnowledgeFindings(
            summary="See INC-0907.", relevant_docs=[], similar_incidents=[], recommended_checks=[]
        ),
        "rca": make_rca([(501, 1, True), (501, 2, False)]),
        "remediation": make_proposal(),
    }


FAKED_AGENTS = [
    (triage_agent, "run_triage", "triage"),
    (log_agent, "run_log_agent", "log"),
    (database_agent, "run_database_agent", "database"),
    (configuration_agent, "run_configuration_agent", "configuration"),
    (deployment_agent, "run_deployment_agent", "deployment"),
    (knowledge_agent, "run_knowledge_agent", "knowledge"),
    (rca_agent, "run_rca_agent", "rca"),
    (remediation_agent, "run_remediation_agent", "remediation"),
]
