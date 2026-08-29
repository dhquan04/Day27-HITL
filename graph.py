"""State, routing, and execution nodes for the churn-risk HITL workflow."""

from datetime import datetime, timezone
from pathlib import Path
from typing import TypedDict
from uuid import uuid4

from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph

from audit_store import AuditStore
from models import AuditEntry


HIGH_RISK_ACTION = "increase_credit_limit"
LOW_RISK_ACTIONS = {"send_email"}
AUTO_EXECUTE_THRESHOLD = 0.85
SUGGEST_THRESHOLD = 0.70
AUDIT_LOG_PATH = Path(__file__).with_name("audit_log.json")
AGENT_ID = "churn-risk-agent"


class GraphState(TypedDict):
    """Persistent state passed between nodes in the workflow."""

    customer_id: str
    session_id: str
    total_operating_income: float
    churn_probability: float
    proposed_action: str
    confidence_score: float
    reasoning: str
    human_decision: str | None
    reviewer_id: str
    edited_action: str | None
    routing_tier: str
    review_question: str
    execution_status: str


def create_initial_state(
    customer_id: str,
    total_operating_income: float = 0.0,
    churn_probability: float = 0.0,
    session_id: str | None = None,
) -> GraphState:
    """Create a complete initial state for a customer evaluation."""

    if total_operating_income < 0:
        raise ValueError("total_operating_income must be non-negative")
    if not 0.0 <= churn_probability <= 1.0:
        raise ValueError("churn_probability must be between 0.0 and 1.0")

    return {
        "customer_id": customer_id,
        "session_id": session_id or str(uuid4()),
        "total_operating_income": total_operating_income,
        "churn_probability": churn_probability,
        "proposed_action": "",
        "confidence_score": 0.0,
        "reasoning": "",
        "human_decision": None,
        "reviewer_id": "",
        "edited_action": None,
        "routing_tier": "pending",
        "review_question": "",
        "execution_status": "pending_evaluation",
    }


def evaluate_customer(state: GraphState) -> dict[str, str | float]:
    """Evaluate customer value and churn risk, then propose a retention action.

    This deterministic implementation stands in for an LLM so the lab can run
    without an API key. Policy enforcement is deliberately left to routing.
    """

    toi = state["total_operating_income"]
    churn_probability = state["churn_probability"]

    if toi < 0:
        raise ValueError("total_operating_income must be non-negative")
    if not 0.0 <= churn_probability <= 1.0:
        raise ValueError("churn_probability must be between 0.0 and 1.0")

    if churn_probability >= 0.75 and toi >= 100_000:
        result = {
            "proposed_action": "increase_credit_limit",
            "confidence_score": round(min(0.99, 0.80 + churn_probability * 0.19), 2),
            "reasoning": (
                "Customer has high churn probability and high operating income; "
                "a credit-limit increase may improve retention. This financial "
                "action still requires policy review."
            ),
        }
    else:
        # Deliberately spans all three confidence zones for lab demonstrations.
        confidence = 0.55 + abs(churn_probability - 0.50) * 0.80
        result = {
            "proposed_action": "send_email",
            "confidence_score": round(min(0.95, confidence), 2),
            "reasoning": (
                "Customer does not meet both the high-churn and high-income "
                "criteria for a financial action; use a retention email."
            ),
        }

    append_audit_entry(
        {**state, **result},
        reviewer_id="system",
        decision="proposed",
        event_type="agent_proposal",
        payload={"reasoning": result["reasoning"]},
    )
    return result


def classify_action(state: GraphState) -> dict[str, str]:
    """Assign policy override, auto, suggest, or ask before routing."""

    action = state["proposed_action"]
    confidence = state["confidence_score"]
    if action == HIGH_RISK_ACTION:
        tier = "policy_override"
        question = "Verify customer income and approve, reject, or edit this financial action."
    elif confidence >= AUTO_EXECUTE_THRESHOLD:
        tier = "auto"
        question = ""
    elif confidence >= SUGGEST_THRESHOLD:
        tier = "suggest"
        question = "Review the suggested retention action before execution."
    else:
        tier = "ask"
        question = (
            "Confidence is low. Is the customer context sufficient, and which "
            "retention action should be used?"
        )

    append_audit_entry(
        state,
        reviewer_id="system",
        decision=tier,
        event_type="routing",
        payload={"next_tier": tier, "review_question": question},
    )
    return {"routing_tier": tier, "review_question": question}


def route_action(state: GraphState) -> str:
    """Choose the next graph node using hard policy and confidence rules.

    The hard policy is evaluated first, so a high confidence score can never
    auto-execute an ``increase_credit_limit`` action.
    """

    action = state["proposed_action"]
    confidence = state["confidence_score"]

    if not 0.0 <= confidence <= 1.0:
        raise ValueError("confidence_score must be between 0.0 and 1.0")

    # Rule 1: hard policy override always forces human review.
    if action == HIGH_RISK_ACTION:
        return "execute_high_risk_action"

    if action not in LOW_RISK_ACTIONS:
        raise ValueError(f"Unsupported proposed_action: {action!r}")

    # Rule 2: only a known low-risk action with sufficient confidence can run.
    if confidence >= AUTO_EXECUTE_THRESHOLD:
        return "execute_low_risk_action"

    # Both suggest and ask tiers require the same interrupted review node.
    return "execute_high_risk_action"


def execute_low_risk_action(state: GraphState) -> dict[str, str]:
    """Auto-execute an action that passed the low-risk routing rules."""

    append_audit_entry(
        state,
        reviewer_id="system",
        decision="auto_execute",
        event_type="execution",
    )
    return {"execution_status": f"executed:{state['proposed_action']}"}


def execute_reviewed_action(state: GraphState) -> dict[str, str]:
    """Execute or abort a reviewed action based on the human decision."""

    decision = state["human_decision"]
    reviewer_id = state["reviewer_id"].strip()
    if decision not in {"approve", "reject", "edit"}:
        return {"execution_status": "blocked_missing_human_decision"}
    if not reviewer_id:
        return {"execution_status": "blocked_missing_reviewer_id"}

    final_action = (
        state["edited_action"] if decision == "edit" else state["proposed_action"]
    )
    if decision == "edit" and not final_action:
        return {"execution_status": "blocked_missing_edited_action"}

    append_audit_entry(
        state,
        reviewer_id=reviewer_id,
        decision=decision,
        action=final_action,
        event_type="execution",
    )

    if decision == "approve":
        return {"execution_status": f"executed:{final_action}"}
    if decision == "edit":
        return {
            "proposed_action": final_action,
            "execution_status": f"executed_edited:{final_action}",
        }
    if decision == "reject":
        return {"execution_status": "aborted_by_reviewer"}

    raise ValueError(f"Unsupported human decision: {decision!r}")


def execute_high_risk_action(state: GraphState) -> dict[str, str]:
    """Execute a policy-overridden action only after human review."""

    return execute_reviewed_action(state)


def append_audit_entry(
    state: GraphState,
    reviewer_id: str,
    decision: str,
    action: str | None = None,
    event_type: str = "decision",
    payload: dict | None = None,
) -> AuditEntry:
    """Validate and append one event to PostgreSQL or the JSON fallback."""

    entry = AuditEntry(
        timestamp=datetime.now(timezone.utc).isoformat(),
        agent_id=AGENT_ID,
        action=action or state["proposed_action"],
        confidence=state["confidence_score"],
        reviewer_id=reviewer_id,
        decision=decision,
        session_id=state.get("session_id", "legacy"),
        customer_id=state.get("customer_id", "unknown"),
        event_type=event_type,
        payload=payload or {},
    )
    AuditStore(json_path=AUDIT_LOG_PATH).append(entry)
    return entry


def build_graph():
    """Build and compile the HITL workflow with persistent checkpoints."""

    builder = StateGraph(GraphState)
    builder.add_node("evaluate_customer", evaluate_customer)
    builder.add_node("classify_action", classify_action)
    builder.add_node("execute_low_risk_action", execute_low_risk_action)
    builder.add_node("execute_high_risk_action", execute_high_risk_action)

    builder.add_edge(START, "evaluate_customer")
    builder.add_edge("evaluate_customer", "classify_action")
    builder.add_conditional_edges(
        "classify_action",
        route_action,
        {
            "execute_low_risk_action": "execute_low_risk_action",
            "execute_high_risk_action": "execute_high_risk_action",
        },
    )
    builder.add_edge("execute_low_risk_action", END)
    builder.add_edge("execute_high_risk_action", END)

    memory = MemorySaver()
    return builder.compile(
        checkpointer=memory,
        interrupt_before=["execute_high_risk_action"],
    )


graph = build_graph()
