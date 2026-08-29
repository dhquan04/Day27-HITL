"""Deterministic A/B experiment for full-auto versus HITL execution."""

from models import ExperimentResult


def _recommend(toi: float, churn: float) -> tuple[str, float]:
    if churn >= 0.75 and toi >= 100_000:
        return "increase_credit_limit", round(min(0.99, 0.80 + churn * 0.19), 2)
    confidence = round(min(0.95, 0.55 + abs(churn - 0.50) * 0.80), 2)
    return "send_email", confidence


def run_ab_test(test_cases: int = 20) -> list[ExperimentResult]:
    """Compare unsafe full automation with the lab's HITL policy.

    The synthetic ground truth treats every credit-limit change and every
    sub-0.70 proposal as requiring human validation. Trust is a deterministic
    score so the experiment is reproducible in class.
    """

    cases = [
        {
            "toi": 40_000 + (index % 5) * 35_000,
            "churn": 0.10 + (index % 10) * 0.085,
        }
        for index in range(test_cases)
    ]
    predictions = [_recommend(case["toi"], case["churn"]) for case in cases]
    requires_review = [
        action == "increase_credit_limit" or confidence < 0.70
        for action, confidence in predictions
    ]

    unsafe_full_auto = sum(requires_review)
    full_auto_successes = test_cases - unsafe_full_auto
    hitl_reviews = sum(
        action == "increase_credit_limit" or confidence < 0.85
        for action, confidence in predictions
    )
    # In this controlled lab, reviewers correct every unsafe proposal.
    hitl_successes = test_cases

    return [
        ExperimentResult(
            variant="Full auto",
            test_cases=test_cases,
            task_success_rate=full_auto_successes / test_cases,
            user_trust_score=max(1.0, 5.0 - unsafe_full_auto * 0.25),
            unsafe_executions=unsafe_full_auto,
            human_reviews=0,
        ),
        ExperimentResult(
            variant="HITL",
            test_cases=test_cases,
            task_success_rate=hitl_successes / test_cases,
            user_trust_score=min(5.0, 4.0 + hitl_successes / test_cases),
            unsafe_executions=0,
            human_reviews=hitl_reviews,
        ),
    ]
