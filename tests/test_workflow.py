"""End-to-end checks for the churn-risk HITL lab."""

import json
import os
import tempfile
import unittest
from pathlib import Path
from uuid import uuid4

from streamlit.testing.v1 import AppTest

import graph as graph_module
from analytics import run_ab_test
from audit_store import AuditStore, approval_metrics
from graph import (
    GraphState,
    create_initial_state,
    evaluate_customer,
    execute_high_risk_action,
    execute_low_risk_action,
    graph,
    route_action,
)


PROJECT_ROOT = Path(__file__).resolve().parents[1]


class WorkflowTests(unittest.TestCase):
    def setUp(self) -> None:
        self.original_database_url = os.environ.pop("DATABASE_URL", None)
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.original_audit_path = graph_module.AUDIT_LOG_PATH
        graph_module.AUDIT_LOG_PATH = (
            Path(self.temporary_directory.name) / "audit_log.json"
        )
        graph_module.AUDIT_LOG_PATH.write_text("[]", encoding="utf-8")

    def tearDown(self) -> None:
        if self.original_database_url is not None:
            os.environ["DATABASE_URL"] = self.original_database_url
        graph_module.AUDIT_LOG_PATH = self.original_audit_path
        self.temporary_directory.cleanup()

    @staticmethod
    def config() -> dict:
        return {"configurable": {"thread_id": str(uuid4())}}

    def test_required_state_fields_and_agent_output(self) -> None:
        required_fields = {
            "customer_id",
            "proposed_action",
            "confidence_score",
            "reasoning",
            "human_decision",
        }
        self.assertTrue(required_fields.issubset(GraphState.__annotations__))

        state = create_initial_state("CUST001", 250_000, 0.85)
        output = evaluate_customer(state)
        self.assertEqual(
            {"proposed_action", "confidence_score", "reasoning"}, set(output)
        )
        self.assertLessEqual(0.0, output["confidence_score"])
        self.assertLessEqual(output["confidence_score"], 1.0)
        self.assertTrue(output["reasoning"])

    def test_all_routing_rules(self) -> None:
        state = create_initial_state("CUST001", 100_000, 0.5)

        state.update(proposed_action="increase_credit_limit", confidence_score=0.99)
        self.assertEqual(route_action(state), "execute_high_risk_action")

        state.update(proposed_action="send_email", confidence_score=0.90)
        self.assertEqual(route_action(state), "execute_low_risk_action")

        state.update(proposed_action="send_email", confidence_score=0.82)
        self.assertEqual(route_action(state), "execute_high_risk_action")

        state.update(proposed_action="send_email", confidence_score=0.58)
        self.assertEqual(route_action(state), "execute_high_risk_action")

    def test_interrupt_persists_state_and_approve_resumes(self) -> None:
        config = self.config()
        initial = create_initial_state("CUST-HIGH", 250_000, 0.85)
        graph.invoke(initial, config)

        pending = graph.get_state(config)
        self.assertEqual(pending.next, ("execute_high_risk_action",))
        self.assertEqual(pending.values["customer_id"], "CUST-HIGH")
        self.assertEqual(pending.values["execution_status"], "pending_evaluation")

        graph.update_state(
            config,
            {"human_decision": "approve", "reviewer_id": "operator_01"},
        )
        completed = graph.invoke(None, config)
        self.assertEqual(
            completed["execution_status"], "executed:increase_credit_limit"
        )

    def test_low_risk_auto_executes_without_interrupt(self) -> None:
        config = self.config()
        completed = graph.invoke(
            create_initial_state("CUST-LOW", 50_000, 0.10), config
        )
        self.assertFalse(graph.get_state(config).next)
        self.assertEqual(completed["execution_status"], "executed:send_email")

    def test_audit_appends_approve_reject_edit_and_auto_execute(self) -> None:
        base = create_initial_state("CUST001", 250_000, 0.85)
        base.update(
            proposed_action="increase_credit_limit",
            confidence_score=0.96,
            reviewer_id="operator_01",
        )

        execute_low_risk_action(dict(base, proposed_action="send_email"))
        execute_high_risk_action(dict(base, human_decision="approve"))
        execute_high_risk_action(dict(base, human_decision="reject"))
        execute_high_risk_action(
            dict(base, human_decision="edit", edited_action="send_email")
        )

        entries = json.loads(
            graph_module.AUDIT_LOG_PATH.read_text(encoding="utf-8")
        )
        self.assertEqual(
            [entry["decision"] for entry in entries],
            ["auto_execute", "approve", "reject", "edit"],
        )
        required_fields = {
            "timestamp",
            "agent_id",
            "action",
            "confidence",
            "reviewer_id",
            "decision",
        }
        self.assertTrue(all(required_fields.issubset(entry) for entry in entries))

    def test_audit_replay_export_and_progressive_metrics(self) -> None:
        state = create_initial_state("CUST001", 250_000, 0.85, "SESSION-1")
        state.update(
            proposed_action="increase_credit_limit",
            confidence_score=0.96,
            reviewer_id="operator_01",
        )
        for decision in ["approve"] * 19 + ["reject"]:
            graph_module.append_audit_entry(
                state,
                reviewer_id="operator_01",
                decision=decision,
                event_type="human_decision",
            )

        store = AuditStore(json_path=graph_module.AUDIT_LOG_PATH)
        replay = store.list_events("SESSION-1")
        self.assertEqual(len(replay), 20)
        self.assertIn("SESSION-1", store.export_csv("SESSION-1"))
        metrics = approval_metrics(replay)
        self.assertEqual(metrics["approval_rate"], 0.95)
        self.assertTrue(metrics["ready_for_more_autonomy"])

    def test_ab_experiment_runs_twenty_cases(self) -> None:
        results = run_ab_test(20)
        self.assertEqual({result.variant for result in results}, {"Full auto", "HITL"})
        self.assertTrue(all(result.test_cases == 20 for result in results))
        full_auto = next(result for result in results if result.variant == "Full auto")
        hitl = next(result for result in results if result.variant == "HITL")
        self.assertGreater(hitl.task_success_rate, full_auto.task_success_rate)
        self.assertGreater(hitl.user_trust_score, full_auto.user_trust_score)
        self.assertEqual(hitl.unsafe_executions, 0)

    def test_suggest_and_ask_tiers_interrupt_before_execution(self) -> None:
        suggest_config = self.config()
        graph.invoke(create_initial_state("SUGGEST", 50_000, 0.80), suggest_config)
        suggest = graph.get_state(suggest_config)
        self.assertEqual(suggest.next, ("execute_high_risk_action",))
        self.assertEqual(suggest.values["routing_tier"], "suggest")

        ask_config = self.config()
        graph.invoke(create_initial_state("ASK", 50_000, 0.50), ask_config)
        pending = graph.get_state(ask_config)
        self.assertEqual(pending.next, ("execute_high_risk_action",))
        self.assertEqual(pending.values["routing_tier"], "ask")
        self.assertTrue(pending.values["review_question"])

    def test_streamlit_renders_pending_action_and_controls(self) -> None:
        app = AppTest.from_file(PROJECT_ROOT / "app.py").run(timeout=10)
        self.assertFalse(app.exception)
        next(button for button in app.button if button.label == "Run evaluation").click()
        app.run(timeout=10)

        self.assertFalse(app.exception)
        button_labels = {button.label for button in app.button}
        self.assertTrue({"Approve", "Reject", "Edit"}.issubset(button_labels))
        self.assertTrue(any(metric.label == "Confidence" for metric in app.metric))
        self.assertTrue(any("increase_credit_limit" in item.value for item in app.markdown))
        self.assertTrue(any(item.label == "Reviewer ID" for item in app.text_input))

    def open_pending_app(self) -> AppTest:
        app = AppTest.from_file(PROJECT_ROOT / "app.py").run(timeout=10)
        next(button for button in app.button if button.label == "Run evaluation").click()
        app.run(timeout=10)
        next(item for item in app.text_input if item.label == "Reviewer ID").input(
            "operator_01"
        )
        return app

    def test_streamlit_approve_resumes_and_executes(self) -> None:
        app = self.open_pending_app()
        next(button for button in app.button if button.label == "Approve").click()
        app.run(timeout=10)
        self.assertFalse(app.exception)
        self.assertTrue(
            any("executed:increase_credit_limit" in item.value for item in app.success)
        )

    def test_streamlit_reject_resumes_and_aborts(self) -> None:
        app = self.open_pending_app()
        next(button for button in app.button if button.label == "Reject").click()
        app.run(timeout=10)
        self.assertFalse(app.exception)
        self.assertTrue(any("No action was executed" in item.value for item in app.error))

    def test_streamlit_edit_resumes_with_replacement_action(self) -> None:
        app = self.open_pending_app()
        next(button for button in app.button if button.label == "Edit").click()
        app.run(timeout=10)
        next(item for item in app.selectbox if item.label == "Replacement action").select(
            "send_email"
        )
        next(
            button for button in app.button if button.label == "Save edit and continue"
        ).click()
        app.run(timeout=10)
        self.assertFalse(app.exception)
        self.assertTrue(
            any("executed_edited:send_email" in item.value for item in app.success)
        )


if __name__ == "__main__":
    unittest.main()
