"""Trace event schema shared by every stage, orchestrator and the trace viewer."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

EventKind = Literal[
    "llm_call", "tool_call", "stage_start", "stage_end", "result", "error", "escalation"
]


def _now() -> datetime:
    return datetime.now(UTC)


class TraceEvent(BaseModel):
    """One step of one run on one issue. Serialized as a single JSON line."""

    run_id: str
    issue_id: str
    stage: str
    step: int
    kind: EventKind
    ts: datetime = Field(default_factory=_now)

    model: str | None = None
    settings: dict[str, Any] | None = None
    prompt: Any = None
    response: Any = None

    tool: str | None = None
    args: dict[str, Any] | None = None
    result: Any = None
    is_error: bool | None = None  # tool_call: the tool returned an error to the model
    retries: int | None = None  # tool_call: transient failures retried before this result

    tokens_in: int | None = None
    tokens_out: int | None = None
    cost_usd: float | None = None
    duration_ms: float | None = None
