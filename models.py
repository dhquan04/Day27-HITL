"""Validated data models used by the audit trail and analytics."""

from typing import Any

from pydantic import BaseModel, Field


class AuditEntry(BaseModel):
    """A record of the agent proposal and the human review decision."""

    timestamp: str
    agent_id: str
    action: str
    confidence: float = Field(ge=0.0, le=1.0)
    reviewer_id: str
    decision: str
    session_id: str = "legacy"
    customer_id: str = "unknown"
    event_type: str = "decision"
    payload: dict[str, Any] = Field(default_factory=dict)


class ExperimentResult(BaseModel):
    """Aggregated outcome of the deterministic full-auto versus HITL test."""

    variant: str
    test_cases: int
    task_success_rate: float = Field(ge=0.0, le=1.0)
    user_trust_score: float = Field(ge=0.0, le=5.0)
    unsafe_executions: int = Field(ge=0)
    human_reviews: int = Field(ge=0)
