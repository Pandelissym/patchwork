"""Anthropic Messages API adapter built on httpx (no SDK dependency)."""

from __future__ import annotations

import os
import random
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import httpx

from patchwork.llm.base import LLMError, LLMResponse, Message, ToolCall, Usage

DEFAULT_BASE_URL = "https://api.anthropic.com"
API_VERSION = "2023-06-01"
RETRY_STATUSES = frozenset({408, 409, 429, 500, 502, 503, 504, 529})
CACHE_READ_FACTOR = 0.1
CACHE_WRITE_FACTOR = 1.25


@dataclass(frozen=True)
class ModelPrice:
    """USD per million tokens."""

    input: float
    output: float


# Public list prices; check https://docs.anthropic.com/en/docs/about-claude/pricing before a
# paid run and pass ``pricing=`` to override. Looked up by longest matching id prefix, so dated
# ids such as ``claude-sonnet-4-5-20250929`` resolve to their family.
PRICING: dict[str, ModelPrice] = {
    "claude-opus-4-5": ModelPrice(5.0, 25.0),
    "claude-opus-4-1": ModelPrice(15.0, 75.0),
    "claude-opus-4": ModelPrice(15.0, 75.0),
    "claude-sonnet-4-5": ModelPrice(3.0, 15.0),
    "claude-sonnet-4": ModelPrice(3.0, 15.0),
    "claude-haiku-4-5": ModelPrice(1.0, 5.0),
    "claude-3-5-haiku": ModelPrice(0.8, 4.0),
}


def lookup_price(model: str, table: Mapping[str, ModelPrice] = PRICING) -> ModelPrice:
    matches = [key for key in table if model == key or model.startswith(key + "-")]
    if not matches:
        raise LLMError(
            f"No pricing for model {model!r}; add it to PRICING or pass pricing= so cost is tracked"
        )
    return table[max(matches, key=len)]


def compute_cost(
    price: ModelPrice,
    *,
    input_tokens: int,
    output_tokens: int,
    cache_read_tokens: int = 0,
    cache_write_tokens: int = 0,
) -> float:
    per_token_in = price.input / 1_000_000
    return (
        input_tokens * per_token_in
        + cache_read_tokens * per_token_in * CACHE_READ_FACTOR
        + cache_write_tokens * per_token_in * CACHE_WRITE_FACTOR
        + output_tokens * price.output / 1_000_000
    )


def to_anthropic_messages(messages: Sequence[Message]) -> tuple[str, list[dict[str, Any]]]:
    """Split out the system prompt and convert turns to Messages API blocks."""
    system: list[str] = []
    out: list[dict[str, Any]] = []
    for msg in messages:
        if msg.role == "system":
            system.append(str(msg.content))
        elif msg.role == "user":
            out.append({"role": "user", "content": msg.content})
        elif msg.role == "assistant":
            blocks: list[dict[str, Any]] = []
            if msg.content:
                blocks.append({"type": "text", "text": str(msg.content)})
            blocks += [
                {"type": "tool_use", "id": c.id, "name": c.name, "input": c.arguments}
                for c in msg.tool_calls
            ]
            out.append({"role": "assistant", "content": blocks or ""})
        else:  # tool result; consecutive results share one user turn
            block: dict[str, Any] = {
                "type": "tool_result",
                "tool_use_id": msg.tool_call_id,
                "content": str(msg.content),
            }
            if msg.is_error:
                block["is_error"] = True
            last = out[-1] if out else None
            if last and last["role"] == "user" and isinstance(last["content"], list):
                last["content"].append(block)
            else:
                out.append({"role": "user", "content": [block]})
    return "\n\n".join(system), out


class AnthropicClient:
    """Implements ``LLMClient`` over the Messages API with retries and cost accounting."""

    def __init__(
        self,
        api_key: str,
        *,
        base_url: str = DEFAULT_BASE_URL,
        http: httpx.Client | None = None,
        pricing: Mapping[str, ModelPrice] | None = None,
        max_retries: int = 4,
        backoff_base_s: float = 1.0,
        backoff_max_s: float = 30.0,
        timeout_s: float = 120.0,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        if not api_key:
            raise ValueError("An Anthropic API key is required")
        self._api_key = api_key
        self._url = base_url.rstrip("/") + "/v1/messages"
        self._http = http or httpx.Client(timeout=timeout_s)
        self._owns_http = http is None
        self._pricing = dict(pricing) if pricing is not None else PRICING
        self._max_retries = max_retries
        self._backoff_base = backoff_base_s
        self._backoff_max = backoff_max_s
        self._sleep = sleep

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None, **kwargs: Any) -> AnthropicClient:
        env = os.environ if env is None else env
        key = env.get("ANTHROPIC_API_KEY", "")
        if not key:
            raise ValueError("ANTHROPIC_API_KEY is not set")
        return cls(key, base_url=env.get("ANTHROPIC_BASE_URL") or DEFAULT_BASE_URL, **kwargs)

    def close(self) -> None:
        if self._owns_http:
            self._http.close()

    def complete(
        self,
        messages: Sequence[Message],
        *,
        model: str,
        tools: Sequence[dict[str, Any]] | None = None,
        **settings: Any,
    ) -> LLMResponse:
        price = lookup_price(model, self._pricing)  # fail before spending anything
        system, turns = to_anthropic_messages(messages)
        body: dict[str, Any] = {"max_tokens": 4096, **settings, "model": model, "messages": turns}
        if system:
            body["system"] = system
        if tools:
            body["tools"] = [
                {
                    "name": t["name"],
                    "description": t.get("description", ""),
                    "input_schema": t["parameters"],
                }
                for t in tools
            ]
        data = self._post(body)
        return self._parse(data, model, price)

    def _post(self, body: dict[str, Any]) -> dict[str, Any]:
        headers = {
            "x-api-key": self._api_key,
            "anthropic-version": API_VERSION,
            "content-type": "application/json",
        }
        last = "no attempt made"
        for attempt in range(self._max_retries + 1):
            retry_after: float | None = None
            try:
                resp = self._http.post(self._url, json=body, headers=headers)
            except httpx.TransportError as exc:
                last = f"{type(exc).__name__}: {exc}"
            else:
                if resp.status_code == 200:
                    return resp.json()
                last = f"HTTP {resp.status_code}: {resp.text[:500]}"
                if resp.status_code not in RETRY_STATUSES:
                    raise LLMError(f"Anthropic request failed ({last})")
                retry_after = _retry_after(resp)
            if attempt < self._max_retries:
                delay = min(self._backoff_base * 2**attempt, self._backoff_max)
                delay *= random.uniform(0.5, 1.0)
                self._sleep(max(delay, retry_after or 0.0))
        raise LLMError(f"Anthropic request failed after {self._max_retries + 1} attempts ({last})")

    @staticmethod
    def _parse(data: dict[str, Any], model: str, price: ModelPrice) -> LLMResponse:
        text_parts: list[str] = []
        calls: list[ToolCall] = []
        for block in data.get("content", []):
            if block.get("type") == "text":
                text_parts.append(block.get("text", ""))
            elif block.get("type") == "tool_use":
                calls.append(
                    ToolCall(id=block["id"], name=block["name"], arguments=block.get("input") or {})
                )
        u = data.get("usage") or {}
        plain = u.get("input_tokens", 0)
        read = u.get("cache_read_input_tokens", 0)
        write = u.get("cache_creation_input_tokens", 0)
        out_tokens = u.get("output_tokens", 0)
        cost = compute_cost(
            price,
            input_tokens=plain,
            output_tokens=out_tokens,
            cache_read_tokens=read,
            cache_write_tokens=write,
        )
        return LLMResponse(
            model=data.get("model", model),
            text="".join(text_parts),
            tool_calls=calls,
            stop_reason=data.get("stop_reason"),
            usage=Usage(tokens_in=plain + read + write, tokens_out=out_tokens, cost_usd=cost),
        )


def _retry_after(resp: httpx.Response) -> float | None:
    try:
        return float(resp.headers["retry-after"])
    except KeyError, ValueError:
        return None
