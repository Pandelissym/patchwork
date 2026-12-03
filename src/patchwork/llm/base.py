"""The interface every model provider adapter implements.

Tool definitions are passed as ``{"name", "description", "parameters"}`` dicts, where
``parameters`` is a JSON schema; each adapter maps them to its provider's format.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Literal, Protocol

from pydantic import BaseModel, Field


class ToolCall(BaseModel):
    id: str
    name: str
    arguments: dict[str, Any]


class Message(BaseModel):
    """``tool_calls`` is only set on assistant turns; ``tool`` turns answer one via its id."""

    role: Literal["system", "user", "assistant", "tool"]
    content: Any = ""
    tool_call_id: str | None = None
    tool_calls: list[ToolCall] = Field(default_factory=list)
    is_error: bool = False  # for ``tool`` turns: the tool failed


class LLMError(RuntimeError):
    """A model call failed for good (retries exhausted or a non-retryable response)."""


class Usage(BaseModel):
    tokens_in: int = 0
    tokens_out: int = 0
    cost_usd: float = 0.0


class LLMResponse(BaseModel):
    model: str
    text: str = ""
    tool_calls: list[ToolCall] = Field(default_factory=list)
    stop_reason: str | None = None
    usage: Usage = Field(default_factory=Usage)


class LLMClient(Protocol):
    def complete(
        self,
        messages: Sequence[Message],
        *,
        model: str,
        tools: Sequence[dict[str, Any]] | None = None,
        **settings: Any,
    ) -> LLMResponse: ...


class FakeLLM:
    """Returns pre-scripted responses in order and records every request."""

    def __init__(self, responses: Sequence[LLMResponse]) -> None:
        self._responses = list(responses)
        self.requests: list[dict[str, Any]] = []

    def complete(
        self,
        messages: Sequence[Message],
        *,
        model: str,
        tools: Sequence[dict[str, Any]] | None = None,
        **settings: Any,
    ) -> LLMResponse:
        self.requests.append(
            {"messages": list(messages), "model": model, "tools": tools, "settings": settings}
        )
        if not self._responses:
            raise RuntimeError("FakeLLM ran out of scripted responses")
        return self._responses.pop(0)
