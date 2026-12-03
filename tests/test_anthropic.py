import json

import httpx
import pytest

from patchwork.llm import AnthropicClient, LLMError, Message, ModelPrice, ToolCall
from patchwork.llm.anthropic import lookup_price, to_anthropic_messages

OK = {
    "model": "claude-sonnet-4-5-20250929",
    "content": [
        {"type": "text", "text": "looking"},
        {"type": "tool_use", "id": "tu_1", "name": "read_file", "input": {"path": "a.py"}},
    ],
    "stop_reason": "tool_use",
    "usage": {"input_tokens": 1000, "output_tokens": 200},
}
USER = [Message(role="user", content="x")]


def make_client(handler, **kwargs):
    sleeps: list[float] = []
    http = httpx.Client(transport=httpx.MockTransport(handler))
    client = AnthropicClient("sk-test", http=http, sleep=sleeps.append, **kwargs)
    return client, sleeps


def test_request_shape_and_response_parsing():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["headers"] = request.headers
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json=OK)

    client, _ = make_client(handler, base_url="http://proxy.local/")
    schema = {"type": "object"}
    tools = [{"name": "read_file", "description": "d", "parameters": schema}]
    resp = client.complete(
        [Message(role="system", content="be brief"), Message(role="user", content="hi")],
        model="claude-sonnet-4-5-20250929",
        tools=tools,
        temperature=0,
    )
    assert seen["url"] == "http://proxy.local/v1/messages"
    assert seen["headers"]["x-api-key"] == "sk-test"
    assert seen["headers"]["anthropic-version"]
    body = seen["body"]
    assert body["system"] == "be brief"
    assert body["messages"] == [{"role": "user", "content": "hi"}]
    assert body["tools"] == [{"name": "read_file", "description": "d", "input_schema": schema}]
    assert body["temperature"] == 0
    assert body["max_tokens"] > 0
    assert resp.text == "looking"
    assert resp.tool_calls == [ToolCall(id="tu_1", name="read_file", arguments={"path": "a.py"})]
    assert resp.stop_reason == "tool_use"
    assert resp.usage.tokens_in == 1000
    assert resp.usage.tokens_out == 200
    assert resp.usage.cost_usd == pytest.approx(1000 * 3 / 1e6 + 200 * 15 / 1e6)


def test_cache_tokens_priced_separately():
    usage = {
        "input_tokens": 100,
        "output_tokens": 0,
        "cache_read_input_tokens": 1000,
        "cache_creation_input_tokens": 400,
    }
    client, _ = make_client(lambda r: httpx.Response(200, json={**OK, "usage": usage}))
    resp = client.complete(USER, model="claude-sonnet-4-5")
    assert resp.usage.cost_usd == pytest.approx((100 + 1000 * 0.1 + 400 * 1.25) * 3 / 1e6)
    assert resp.usage.tokens_in == 1500


def test_retries_transient_errors_with_backoff():
    calls = []

    def handler(request):
        calls.append(1)
        if len(calls) == 1:
            return httpx.Response(529, json={"error": "overloaded"})
        if len(calls) == 2:
            return httpx.Response(429, headers={"retry-after": "7"}, text="slow down")
        if len(calls) == 3:
            raise httpx.ConnectError("boom")
        return httpx.Response(200, json=OK)

    client, sleeps = make_client(handler)
    assert client.complete(USER, model="claude-sonnet-4-5").text
    assert len(calls) == 4
    assert len(sleeps) == 3
    assert sleeps[1] >= 7  # honours retry-after
    assert 0 < sleeps[0] <= 1.0  # first backoff is base * jitter


def test_gives_up_after_max_retries():
    client, sleeps = make_client(lambda r: httpx.Response(500, text="nope"), max_retries=2)
    with pytest.raises(LLMError, match="after 3 attempts"):
        client.complete(USER, model="claude-sonnet-4-5")
    assert len(sleeps) == 2


def test_non_retryable_error_fails_fast_without_leaking_key():
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(400, json={"error": {"message": "bad request"}})

    client, sleeps = make_client(handler)
    with pytest.raises(LLMError, match="HTTP 400") as exc:
        client.complete(USER, model="claude-sonnet-4-5")
    assert calls == [1]
    assert not sleeps
    assert "sk-test" not in str(exc.value)


def test_unknown_model_fails_before_any_request():
    calls = []
    client, _ = make_client(lambda r: calls.append(r) or httpx.Response(200, json=OK))
    with pytest.raises(LLMError, match="No pricing"):
        client.complete(USER, model="mystery-1")
    assert not calls


def test_pricing_override_and_prefix_lookup():
    assert lookup_price("claude-sonnet-4-5-20250929").input == 3.0
    assert lookup_price("claude-sonnet-4-20250514").input == 3.0
    assert lookup_price("claude-haiku-4-5").output == 5.0
    client, _ = make_client(
        lambda r: httpx.Response(200, json=OK), pricing={"mystery": ModelPrice(10, 20)}
    )
    resp = client.complete(USER, model="mystery-1")
    assert resp.usage.cost_usd == pytest.approx(1000 * 10 / 1e6 + 200 * 20 / 1e6)


def test_tool_turns_are_converted_and_merged():
    system, turns = to_anthropic_messages(
        [
            Message(role="system", content="s"),
            Message(role="user", content="fix it"),
            Message(
                role="assistant",
                content="",
                tool_calls=[
                    ToolCall(id="a", name="read_file", arguments={"path": "x"}),
                    ToolCall(id="b", name="list_dir", arguments={}),
                ],
            ),
            Message(role="tool", content="ra", tool_call_id="a"),
            Message(role="tool", content="rb", tool_call_id="b", is_error=True),
        ]
    )
    assert system == "s"
    assert turns[1]["content"] == [
        {"type": "tool_use", "id": "a", "name": "read_file", "input": {"path": "x"}},
        {"type": "tool_use", "id": "b", "name": "list_dir", "input": {}},
    ]
    assert turns[2] == {
        "role": "user",
        "content": [
            {"type": "tool_result", "tool_use_id": "a", "content": "ra"},
            {"type": "tool_result", "tool_use_id": "b", "content": "rb", "is_error": True},
        ],
    }


def test_from_env():
    with pytest.raises(ValueError):
        AnthropicClient.from_env({})
    client = AnthropicClient.from_env({"ANTHROPIC_API_KEY": "k", "ANTHROPIC_BASE_URL": "http://x"})
    assert client._url == "http://x/v1/messages"
    client.close()


@pytest.mark.llm
def test_real_api_smoke():
    """Costs a fraction of a cent. Needs ANTHROPIC_API_KEY."""
    client = AnthropicClient.from_env()
    resp = client.complete(
        [Message(role="user", content="Reply with the single word: pong")],
        model="claude-haiku-4-5",
        max_tokens=16,
    )
    assert "pong" in resp.text.lower()
    assert resp.usage.tokens_in > 0
    assert resp.usage.cost_usd > 0
