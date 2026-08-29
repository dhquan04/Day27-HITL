"""Streamlit dashboard for reviewing churn-risk workflow actions."""

from difflib import unified_diff
from uuid import uuid4

import streamlit as st

from analytics import run_ab_test
from audit_store import AuditStore, approval_metrics
from graph import (
    append_audit_entry,
    create_initial_state,
    graph as compiled_graph,
)


st.set_page_config(page_title="Churn Risk HITL", page_icon="👤", layout="centered")


def initialize_session() -> None:
    """Keep the compiled graph and checkpoint identity across Streamlit reruns."""

    if "workflow_graph" not in st.session_state:
        st.session_state.workflow_graph = compiled_graph
    if "audit_store" not in st.session_state:
        st.session_state.audit_store = AuditStore()
    if "thread_id" not in st.session_state:
        st.session_state.thread_id = str(uuid4())
    if "has_workflow" not in st.session_state:
        st.session_state.has_workflow = False
    if "show_editor" not in st.session_state:
        st.session_state.show_editor = False


def current_config() -> dict:
    """Return the LangGraph config for the current review thread."""

    return {"configurable": {"thread_id": st.session_state.thread_id}}


def start_evaluation(customer_id: str, toi: float, churn_probability: float) -> None:
    """Start a fresh checkpointed workflow for one customer."""

    st.session_state.thread_id = str(uuid4())
    st.session_state.has_workflow = True
    st.session_state.show_editor = False
    state = create_initial_state(customer_id, toi, churn_probability)
    state["session_id"] = st.session_state.thread_id
    append_audit_entry(
        state,
        reviewer_id="system",
        decision="started",
        event_type="workflow",
        payload={"toi": toi, "churn_probability": churn_probability},
    )
    st.session_state.workflow_graph.invoke(state, current_config())


def resume_with_decision(
    decision: str,
    reviewer_id: str,
    edited_action: str | None = None,
) -> None:
    """Update the pending checkpoint and resume execution."""

    update = {"human_decision": decision, "reviewer_id": reviewer_id.strip()}
    if edited_action is not None:
        # Preserve the pending route; the reviewed node applies this value.
        update["edited_action"] = edited_action

    workflow_graph = st.session_state.workflow_graph
    pending_state = workflow_graph.get_state(current_config()).values
    append_audit_entry(
        pending_state,
        reviewer_id=reviewer_id.strip(),
        decision=decision,
        action=edited_action,
        event_type="human_decision",
        payload={
            "original_action": pending_state["proposed_action"],
            "edited_action": edited_action,
        },
    )
    workflow_graph.update_state(current_config(), update)
    workflow_graph.invoke(None, current_config())
    st.session_state.show_editor = False


def render_input_form() -> None:
    """Render customer inputs used by the mock reasoning agent."""

    st.subheader("Evaluate a customer")
    with st.form("customer-form"):
        customer_id = st.text_input("Customer ID", value="CUST001")
        toi = st.number_input(
            "Total Operating Income (TOI)",
            min_value=0.0,
            value=250_000.0,
            step=10_000.0,
        )
        churn_probability = st.slider(
            "Churn probability",
            min_value=0.0,
            max_value=1.0,
            value=0.85,
            step=0.01,
        )
        submitted = st.form_submit_button("Run evaluation", type="primary")

    if submitted:
        if not customer_id.strip():
            st.error("Customer ID is required.")
            return
        start_evaluation(customer_id.strip(), toi, churn_probability)
        st.rerun()


def render_action_card(state: dict, pending_node: str) -> None:
    """Show the pending proposal and collect a human decision."""

    tier_labels = {
        "policy_override": "Policy override — mandatory review",
        "suggest": "Suggest — reviewer confirmation required",
        "ask": "Ask — low confidence needs human guidance",
    }
    st.warning(tier_labels.get(state.get("routing_tier"), "Human review required"))
    with st.container(border=True):
        st.caption("PENDING ACTION")
        st.write(f"**Customer ID:** {state['customer_id']}")
        st.write(f"**Proposed action:** `{state['proposed_action']}`")
        st.metric("Confidence", f"{state['confidence_score']:.0%}")
        st.write("**Reasoning**")
        st.write(state["reasoning"])
        if state.get("review_question"):
            st.write("**Question for reviewer**")
            st.info(state["review_question"])

    reviewer_id = st.text_input("Reviewer ID", placeholder="operator_01")

    approve_col, reject_col, edit_col = st.columns(3)
    if approve_col.button("Approve", type="primary", width="stretch"):
        if reviewer_id.strip():
            resume_with_decision("approve", reviewer_id)
            st.rerun()
        else:
            st.error("Reviewer ID is required.")
    if reject_col.button("Reject", width="stretch"):
        if reviewer_id.strip():
            resume_with_decision("reject", reviewer_id)
            st.rerun()
        else:
            st.error("Reviewer ID is required.")
    if edit_col.button("Edit", width="stretch"):
        st.session_state.show_editor = True

    if st.session_state.show_editor:
        with st.form("edit-action-form"):
            edited_action = st.selectbox(
                "Replacement action",
                options=["send_email", "increase_credit_limit"],
                index=(0 if state["proposed_action"] == "send_email" else 1),
            )
            diff = "\n".join(
                unified_diff(
                    [state["proposed_action"] + "\n"],
                    [edited_action + "\n"],
                    fromfile="Agent proposal",
                    tofile="Human edit",
                )
            )
            st.code(diff or "No changes", language="diff")
            confirm_edit = st.form_submit_button("Save edit and continue")

        if confirm_edit:
            if reviewer_id.strip():
                resume_with_decision("edit", reviewer_id, edited_action)
                st.rerun()
            else:
                st.error("Reviewer ID is required.")


def render_workflow_state() -> None:
    """Render either the pending review or the completed execution result."""

    if not st.session_state.has_workflow:
        st.info("Submit customer data to start the workflow.")
        return

    snapshot = st.session_state.workflow_graph.get_state(current_config())
    state = snapshot.values

    review_nodes = {"execute_high_risk_action"}
    pending_review = next((node for node in snapshot.next if node in review_nodes), None)
    if pending_review:
        render_action_card(state, pending_review)
        return

    status = state.get("execution_status", "unknown")
    if status == "aborted_by_reviewer":
        st.error("Action rejected. No action was executed.")
    elif status.startswith("executed"):
        st.success(f"Workflow completed: `{status}`")
    else:
        st.info(f"Workflow status: `{status}`")

    with st.expander("Final state"):
        st.json(dict(state))


def render_audit_dashboard() -> None:
    """Replay sessions, export reports, and show progressive-autonomy metrics."""

    store = st.session_state.audit_store
    events = store.list_events()
    st.subheader("Audit trail")
    st.caption(f"Active backend: {store.backend_name}")
    if not events:
        st.info("No audit events recorded yet.")
        return

    session_ids = sorted(
        {event.get("session_id", "legacy") for event in events}, reverse=True
    )
    selected_session = st.selectbox("Replay session", session_ids)
    replay = store.list_events(selected_session)
    st.dataframe(replay, width="stretch", hide_index=True)
    st.download_button(
        "Export session CSV",
        data=store.export_csv(selected_session),
        file_name=f"audit-{selected_session}.csv",
        mime="text/csv",
    )

    metrics = approval_metrics(events)
    metric_a, metric_b = st.columns(2)
    metric_a.metric("Reviewed actions", metrics["reviewed_actions"])
    metric_b.metric("Approval rate", f"{metrics['approval_rate']:.1%}")
    if metrics["ready_for_more_autonomy"]:
        st.success("Approval rate > 90% over at least 20 reviews: consider a controlled autonomy expansion.")
    else:
        st.info("Keep strict HITL until at least 20 reviews and approval rate > 90%.")


def render_experiment() -> None:
    """Run and display the required 20-case A/B comparison."""

    st.subheader("A/B test: Full auto vs HITL")
    st.write("Synthetic, deterministic comparison over 20 customer cases.")
    if st.button("Run 20-case A/B test"):
        st.session_state.experiment_results = [
            result.model_dump() for result in run_ab_test(20)
        ]
    if "experiment_results" in st.session_state:
        st.dataframe(
            st.session_state.experiment_results,
            width="stretch",
            hide_index=True,
        )


def main() -> None:
    initialize_session()
    st.title("Churn Risk — Human-in-the-Loop")
    st.write(
        "Evaluate customer churn risk, auto-execute safe proposals, and review "
        "actions that are high-risk or have low confidence."
    )
    workflow_tab, audit_tab, experiment_tab = st.tabs(
        ["Workflow", "Audit & metrics", "A/B experiment"]
    )
    with workflow_tab:
        render_input_form()
        st.divider()
        render_workflow_state()
    with audit_tab:
        render_audit_dashboard()
    with experiment_tab:
        render_experiment()


if __name__ == "__main__":
    main()
