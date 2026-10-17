"""SupportOps AI: the internal dashboard Syncora Systems engineers use to investigate and resolve tickets.

UI only. Every action calls an existing workflow function; what is shown comes from dashboard/incident_views.py.
Run with: uv run python -m streamlit run dashboard/streamlit_app.py
"""

import json

import streamlit as st
from sqlalchemy import Engine
from sqlmodel import Session

from app.config import ConfigError
from app.database.engine import get_engine
from app.logging_setup import configure_logging
from app.models.support import IncidentStatus
from dashboard import incident_views as views
from simulations.scenario_01_supplier_inactive import ScenarioError, run_scenario
from workflow.incident_workflow import InvestigationError, investigate_ticket
from workflow.recovery import RecoveryError, find_stuck_incidents, mark_stuck_incident_failed
from workflow.remediation_workflow import DecisionError, decide_action
from workflow.resolution_workflow import ResolutionError, resolve_incident

# Errors the workflows raise on purpose, with a message meant for the engineer.
EXPECTED_ERRORS = (InvestigationError, DecisionError, ResolutionError, RecoveryError, ScenarioError, ConfigError)


@st.cache_resource
def dashboard_engine() -> Engine:
    # Only the engine is cached. Every page load reads fresh data.
    return get_engine()


def request_action(name: str, **params) -> None:
    """Run a long action on the next rerun, with every widget disabled so a click cannot stop it halfway."""
    st.session_state["pending_action"] = {"name": name, "params": params}
    st.rerun()


def show_message(kind: str, text: str) -> None:
    st.session_state.setdefault("messages", []).append((kind, text))


def run_pending_action(engine: Engine, pending: dict, progress_area) -> None:
    name, params = pending["name"], pending["params"]
    with progress_area, st.status(f"Running: {name.replace('_', ' ')}", expanded=True) as status:
        try:
            ACTIONS[name](engine, status, **params)
            status.update(label=f"Finished: {name.replace('_', ' ')}", state="complete")
        except EXPECTED_ERRORS as error:
            status.update(label=f"Stopped: {name.replace('_', ' ')}", state="error")
            show_message("error", str(error))
        finally:
            del st.session_state["pending_action"]
    st.rerun()


def action_investigate(engine: Engine, status, ticket_id: str) -> None:
    state = investigate_ticket(engine, ticket_id, report_progress=lambda step: status.write(views.source_label(step)))
    st.session_state["selected_incident"] = state.incident.incident_number
    show_message("success", f"{state.incident.incident_number} is now {state.incident.status}")


def action_decide(engine: Engine, status, incident_number: str, approve: bool, **decision) -> None:
    status.write("Recording the decision" + (", applying the fix, validating and replying" if approve else ""))
    outcome = decide_action(engine, incident_number, approve=approve, **decision)
    show_message("success", f"{incident_number} is now {outcome.final_status}")


def action_finish(engine: Engine, status, incident_number: str) -> None:
    status.write("Finishing the incident: validation if needed, reply, resolution and indexing")
    outcome = resolve_incident(engine, incident_number)
    show_message("success", f"{incident_number} is now {outcome.final_status}. {outcome.note or ''}")


def action_reset(engine: Engine, status, keep_learned_incidents: bool) -> None:
    status.write("Resetting the lab and playing Scenario 01 (about 10 seconds)")
    run_scenario(engine, keep_learned_incidents=keep_learned_incidents)
    st.session_state.pop("selected_incident", None)
    show_message("success", "Scenario 01 is ready: ticket TKT-1001 is open")


def action_mark_failed(engine: Engine, status, incident_number: str) -> None:
    mark_stuck_incident_failed(engine, incident_number)
    show_message("success", f"{incident_number} marked as failed; its ticket can be investigated again")


ACTIONS = {
    "investigate": action_investigate,
    "decide": action_decide,
    "finish": action_finish,
    "reset": action_reset,
    "mark_failed": action_mark_failed,
}


@st.dialog("Reset the lab and run Scenario 01?")
def confirm_reset(keep_learned_incidents: bool) -> None:
    st.write(
        "This drops every table in supportops_lab, reloads the seed data, empties the application log and plays "
        "Scenario 01 again. All tickets and incidents will be gone."
    )
    if keep_learned_incidents:
        st.write("Incidents resolved earlier stay searchable in the knowledge base.")
    if st.button("Yes, reset", type="primary"):
        request_action("reset", keep_learned_incidents=keep_learned_incidents)


def render_sidebar(engine: Engine, busy: bool) -> None:
    with st.sidebar:
        st.header("Demo controls")
        keep = st.checkbox("Keep learned incidents", disabled=busy, help="Keep earlier resolutions in Pinecone")
        if st.button("Reset and run Scenario 01", disabled=busy):
            confirm_reset(keep)

        st.subheader("Stuck incidents")
        with Session(engine) as session:
            stuck_incidents = find_stuck_incidents(session)
        if not stuck_incidents:
            st.caption("None. Investigations or fixes running for over 15 minutes show up here.")
        for stuck in stuck_incidents:
            st.write(f"{stuck.incident_number}: {stuck.status} for {stuck.minutes_stuck} minutes")
            if stuck.recovery == "mark_failed":
                if st.button(f"Mark {stuck.incident_number} as failed", disabled=busy):
                    request_action("mark_failed", incident_number=stuck.incident_number)
            else:
                st.caption("The fix may already be applied, so finish it instead of marking it failed.")
                if st.button(f"Finish {stuck.incident_number}", disabled=busy):
                    request_action("finish", incident_number=stuck.incident_number)


def render_ticket_list(engine: Engine, busy: bool) -> None:
    st.header("Tickets")
    with Session(engine) as session:
        rows = views.load_ticket_rows(session)
        incident_numbers = views.list_incident_numbers(session)
    if not rows:
        st.info("No tickets yet. Use Reset and run Scenario 01 in the sidebar.")
        return
    st.dataframe(
        [
            {
                "Ticket": row.ticket_id,
                "Customer": row.customer_name,
                "Subject": row.subject,
                "Ticket status": row.ticket_status,
                "Latest incident": row.incident_number or "-",
                "Incident status": row.incident_status or "-",
            }
            for row in rows
        ],
        hide_index=True,
        width="stretch",
    )

    open_column, investigate_column = st.columns(2)
    with investigate_column:
        investigable = [row.ticket_id for row in rows if row.can_investigate]
        if investigable:
            ticket_id = st.selectbox("Ticket to investigate", investigable, disabled=busy)
            if st.button("Investigate", type="primary", disabled=busy):
                request_action("investigate", ticket_id=ticket_id)
        else:
            st.caption("Every ticket already has an active incident.")
    with open_column:
        if incident_numbers:
            current = st.session_state.get("selected_incident")
            index = incident_numbers.index(current) if current in incident_numbers else 0
            st.session_state["selected_incident"] = st.selectbox(
                "Open incident", incident_numbers, index=index, disabled=busy, key="incident_selector"
            )


def render_incident(engine: Engine, busy: bool) -> None:
    incident_number = st.session_state.get("selected_incident")
    if not incident_number:
        return
    with Session(engine) as session:
        view = views.load_incident_view(session, incident_number)
    if view is None:
        return

    incident = view.incident
    st.divider()
    st.header(f"{incident.incident_number}: {incident.status}")
    st.caption(
        f"Ticket {view.ticket.ticket_id} from {view.customer_name}, opened {views.format_utc(view.ticket.created_at)} "
        f"({views.format_local(view.ticket.created_at, view.customer_timezone)}). {view.ticket.subject}"
    )

    render_triage(view)
    render_timeline(view)
    render_evidence(view)
    render_rca(view)
    render_knowledge(view)
    render_proposal(view)
    render_decision_form(view, busy)
    render_outcome(view, busy)


def render_triage(view: views.IncidentView) -> None:
    st.subheader("Triage")
    category_column, severity_column, service_column = st.columns(3)
    category_column.metric("Category", view.incident.category or "-")
    severity_column.metric("Severity", view.incident.severity or "-")
    service_column.metric("Affected service", view.incident.affected_service or "-")
    triage = views.latest_details(view, "triage_agent")
    if triage and not triage.get("failed"):
        st.write(triage["summary"])


def render_timeline(view: views.IncidentView) -> None:
    st.subheader("Timeline (UTC)")
    st.dataframe(
        [{"Time": views.format_utc(entry.time), "Event": entry.event} for entry in views.build_timeline(view)],
        hide_index=True,
        width="stretch",
    )


def render_evidence_row(row) -> None:
    st.write(row.summary)
    if row.raw_excerpt:
        st.code(row.raw_excerpt, language=None)


def render_evidence(view: views.IncidentView) -> None:
    st.subheader("Evidence")
    for group in views.group_evidence_by_source(view):
        with st.expander(f"{group.label} ({len(group.rows)})"):
            for row in group.rows:
                st.caption(f"evidence_id {row.evidence_id}, {views.format_utc(row.created_at)}")
                render_evidence_row(row)
                with st.popover("Full details"):
                    st.json(row.details)


def render_rca(view: views.IncidentView) -> None:
    rca = views.latest_details(view, "rca_agent")
    if not rca or rca.get("failed"):
        return
    st.subheader("Root cause analysis")
    st.markdown(f"**{rca['root_cause']}**")
    st.write(f"Type: {rca['root_cause_type']}, confidence {rca['confidence']}. {rca['confidence_reason']}")

    st.markdown("**Causal chain**")
    for step in rca["causal_chain"]:
        st.write(f"- {step['time_utc'] or '?'}: {step['event']}")

    for deployment in views.ruled_out_deployments(view):
        st.warning(
            f"Deployment ruled out: {deployment.service_name} {deployment.version}, deployed "
            f"{deployment.deployed_at_utc} UTC. {deployment.reason}"
        )
    st.markdown("**Ruled out**")
    for cause in rca["ruled_out"]:
        st.write(f"- {cause['candidate']}: {cause['reason']}")

    st.markdown("**Affected locations**")
    for location in views.location_rows(view):
        line = f"- {location.warehouse_name} (product {location.product_id}): {location.visibility}"
        if location.added_by_check:
            line += ". Added by the location check: the RCA left this warehouse out."
        st.write(line)

    st.markdown("**Supporting evidence**")
    for item in views.supporting_items(view):
        with st.expander(f"{views.source_label(item.source)}: {item.finding}"):
            if item.evidence is None:
                st.caption("The cited evidence row is not part of this incident.")
            else:
                render_evidence_row(item.evidence)
    for warning in rca.get("warnings", []):
        st.caption(warning)


def render_knowledge(view: views.IncidentView) -> None:
    knowledge = views.latest_details(view, "knowledge_agent")
    if not knowledge or knowledge.get("failed"):
        return
    st.subheader("Knowledge")
    st.write(knowledge["summary"])
    for doc in knowledge["relevant_docs"]:
        st.write(f"- {doc['source']}, {doc['section']}: {doc['key_point']}")
    for similar in knowledge["similar_incidents"]:
        who = "same customer" if similar["same_customer"] else "another customer (never name them)"
        st.info(
            f"{similar['incident_number']} ({who}): {similar['why_similar']} Resolved by: {similar['how_resolved']}"
        )


def render_proposal(view: views.IncidentView) -> None:
    action = views.remediation_action(view)
    proposal = views.latest_details(view, "remediation_agent")
    if not proposal:
        return
    st.subheader("Proposed fix")
    st.write(proposal["description"])
    if action is not None:
        st.write(f"Action: {json.dumps(action.parameters)}, risk {action.risk_level}. {proposal['risk_reason']}")
        st.markdown("**Verification plan**")
        for step in action.verification_plan:
            st.write(f"- {step}")
    if proposal.get("alternative"):
        st.caption(f"Alternative ({proposal['alternative']['action_type']}): {proposal['alternative']['description']}")


def render_decision_form(view: views.IncidentView, busy: bool) -> None:
    action = views.remediation_action(view)
    if view.incident.status != IncidentStatus.AWAITING_APPROVAL or action is None:
        return
    st.subheader("Decision")
    st.caption("Demo limitation: the approver is a plain name field, there is no login.")
    with st.form("decision_form"):
        decided_by = st.text_input("Your name", disabled=busy)
        decision_note = st.text_area("Note", disabled=busy)
        confirmed, confirmation_note = False, None
        if action.requires_customer_confirmation:
            st.warning(f"Ask the customer first: {views.confirmation_question(view)}")
            confirmed = st.checkbox("The customer confirmed the change was unintended", disabled=busy)
            confirmation_note = st.text_area("How and when the customer confirmed", disabled=busy)
        approve_column, reject_column = st.columns(2)
        approved = approve_column.form_submit_button("Approve", type="primary", disabled=busy)
        rejected = reject_column.form_submit_button("Reject", disabled=busy)

    if not (approved or rejected):
        return
    if not decided_by.strip() or not decision_note.strip():
        st.error("Enter your name and a note.")
        return
    if approved and action.requires_customer_confirmation and not (confirmed and confirmation_note.strip()):
        st.error("This fix undoes the customer's own change: confirm with them first and record how.")
        return
    request_action(
        "decide",
        incident_number=view.incident.incident_number,
        approve=approved,
        decided_by=decided_by.strip(),
        decision_note=decision_note.strip(),
        customer_confirmed=confirmed,
        customer_confirmation_note=confirmation_note.strip() if confirmation_note else None,
    )


def render_outcome(view: views.IncidentView, busy: bool) -> None:
    validation = views.latest_details(view, "validation")
    if validation:
        st.subheader("Validation")
        st.write("PASS" if validation["passed"] else "FAIL")
        st.dataframe(
            [
                {
                    "Warehouse": view.warehouse_names.get(check["warehouse_id"], check["warehouse_id"]),
                    "Expected": check["expected_qty"],
                    "Found": check["found_qty"],
                    "Log": check["log_code"],
                    "Result": "ok" if check["passed"] else "FAIL",
                }
                for check in validation["checks"]
            ],
            hide_index=True,
            width="stretch",
        )
    if view.incident.status == IncidentStatus.REMEDIATING:
        st.info("The fix is applied but the incident is not finished yet.")
        if st.button("Finish incident", disabled=busy):
            request_action("finish", incident_number=view.incident.incident_number)
    if view.incident.customer_reply:
        st.subheader("Customer reply")
        st.text(view.incident.customer_reply)


def main() -> None:
    st.set_page_config(page_title="SupportOps AI", layout="wide")
    configure_logging()
    engine = dashboard_engine()

    st.title("SupportOps AI")
    st.caption("Internal support tool for Syncora Systems engineers")
    progress_area = st.container()
    for kind, text in st.session_state.pop("messages", []):
        getattr(st, kind)(text)

    pending = st.session_state.get("pending_action")
    busy = pending is not None
    render_sidebar(engine, busy)
    render_ticket_list(engine, busy)
    render_incident(engine, busy)
    if pending:
        run_pending_action(engine, pending, progress_area)


main()
