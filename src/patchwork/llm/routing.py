"""Model routing and spend metering as ``LLMClient`` wrappers (ADR 0015)."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from patchwork.llm.base import LLMClient, LLMResponse, Message, Usage


class RoutingLLM:
    """Maps role names such as ``cheap`` and ``strong`` to concrete model ids.

    Stages ask for a role (the orchestrators take a model per stage), and this rewrites it to the
    configured id before the call, so cache keys and traces carry the real model. Names that are
    not roles pass through, which keeps plain model ids working. ``by_model`` tallies the usage
    of every call by the concrete model that served it.
    """

    def __init__(self, inner: LLMClient, routes: Mapping[str, str] | None = None) -> None:
        self.inner = inner
        self.routes = dict(routes or {})
        self.by_model: dict[str, Usage] = defaultdict(Usage)

    def resolve(self, model: str) -> str:
        return self.routes.get(model, model)

    def complete(
        self,
        messages: Sequence[Message],
        *,
        model: str,
        tools: Sequence[dict[str, Any]] | None = None,
        **settings: Any,
    ) -> LLMResponse:
        concrete = self.resolve(model)
        resp = self.inner.complete(messages, model=concrete, tools=tools, **settings)
        tally = self.by_model[concrete]
        tally.tokens_in += resp.usage.tokens_in
        tally.tokens_out += resp.usage.tokens_out
        tally.cost_usd += resp.usage.cost_usd
        return resp


class MeteredLLM:
    """Counts the dollars of calls that actually went to the provider.

    Put it *inside* a ``CachingLLM`` so cache hits, which cost nothing, are not counted.
    """

    def __init__(self, inner: LLMClient, on_call: Callable[[float], None] | None = None) -> None:
        self.inner = inner
        self.on_call = on_call  # told the running total after every paid call
        self.calls = 0
        self.total_usd = 0.0

    def complete(
        self,
        messages: Sequence[Message],
        *,
        model: str,
        tools: Sequence[dict[str, Any]] | None = None,
        **settings: Any,
    ) -> LLMResponse:
        resp = self.inner.complete(messages, model=model, tools=tools, **settings)
        self.calls += 1
        self.total_usd += resp.usage.cost_usd
        if self.on_call:
            self.on_call(self.total_usd)
        return resp
