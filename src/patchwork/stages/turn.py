"""One model call inside a stage: budget check, the call itself, accounting and the trace event."""

from __future__ import annotations

import time
from collections.abc import Sequence
from typing import Any

from patchwork.budget import Budget
from patchwork.llm import LLMClient, LLMResponse, Message
from patchwork.trace import TraceWriter

MAX_TOKENS = 4096


def dump_messages(messages: Sequence[Message]) -> list[dict[str, Any]]:
    return [m.model_dump(exclude_defaults=True) for m in messages]


def response_record(resp: LLMResponse) -> dict[str, Any]:
    return {
        "text": resp.text,
        "tool_calls": [c.model_dump() for c in resp.tool_calls],
        "stop_reason": resp.stop_reason,
    }


def llm_turn(
    llm: LLMClient,
    messages: list[Message],
    sent: int,
    *,
    model: str,
    tools: Sequence[dict[str, Any]],
    trace: TraceWriter,
    stage: str,
    budget: Budget,
) -> LLMResponse:
    """Call the model and append its reply to ``messages``.

    Raises ``BudgetExceeded`` *before* the call when a limit is used up, so a run can overshoot
    a limit by at most the one call that was already in flight. ``sent`` is how many messages
    earlier calls already logged; only the new ones go in the trace event.
    """
    budget.check()
    start = time.perf_counter()
    resp = llm.complete(messages, model=model, tools=tools, max_tokens=MAX_TOKENS)
    budget.step()
    budget.charge(resp.usage)
    trace.emit(
        stage,
        "llm_call",
        model=resp.model,
        settings={"max_tokens": MAX_TOKENS},
        prompt=dump_messages(messages[sent:]),
        response=response_record(resp),
        tokens_in=resp.usage.tokens_in,
        tokens_out=resp.usage.tokens_out,
        cost_usd=resp.usage.cost_usd,
        duration_ms=(time.perf_counter() - start) * 1000,
    )
    messages.append(Message(role="assistant", content=resp.text, tool_calls=resp.tool_calls))
    return resp
