# 0008. Anthropic adapter over httpx, with cost computed from a pricing table

- **Status:** Accepted
- **Date:** 2026-12-03

## Context

[ADR 0003](0003-provider-agnostic-llm-interface.md) fixed the `LLMClient` interface and said
Anthropic would be the first adapter. Budgets and the cost-per-issue metric need exact token and
dollar accounting in every trace event, and tests must never reach a paid API.

## Decision

`AnthropicClient` (`patchwork.llm.anthropic`) implements `LLMClient` directly against the
Messages API with `httpx`, which is already a dependency; there is no SDK.

- **Tool use.** Tool definitions are provider-neutral `{name, description, parameters}` dicts.
  The adapter maps them to `input_schema`, assistant turns with `tool_calls` to `tool_use` blocks,
  and `role="tool"` turns to `tool_result` blocks, merging consecutive results into one user
  turn as the API requires. `Message` gained `tool_calls` and `is_error` for this.
- **Retries.** Transport errors and HTTP 408, 409, 429, 5xx and 529 are retried with exponential
  backoff and jitter, honouring `retry-after`; other 4xx fail immediately. Exhaustion raises
  `LLMError`. The error text carries the status and the start of the body, never the API key.
- **Cost.** `PRICING` maps model ids to USD per million input and output tokens. Lookup is by
  longest prefix, so dated ids resolve to their family. Cache reads cost 0.1 times and cache
  writes 1.25 times the input price. `tokens_in` includes cached tokens. A model with no price
  entry raises before any request is sent, so no spend goes untracked. `pricing=` overrides the
  table per client.
- **Configuration.** The key comes from `ANTHROPIC_API_KEY`, and `ANTHROPIC_BASE_URL` (or
  `base_url=`) points the client at a proxy or a mock.
- **Testing.** Unit tests use `httpx.MockTransport`. One `llm`-marked smoke test calls the real
  API with a one-word prompt on the cheapest model.

## Alternatives considered

- **The official SDK.** Less code, but it hides retry behaviour and usage fields behind its own
  types, and the cost table would still be ours. The Messages API surface used here is small.
- **Reading cost from the API.** The API reports tokens, not dollars.

## Consequences

- The built-in prices are list prices copied by hand and will go stale. Check them against the
  current pricing page before a paid run, and add any new model id to the table.
- Anything beyond text and tools (streaming, prompt-cache control, images) needs new adapter
  code. Cache accounting is already priced, but the adapter does not yet set cache breakpoints.
- Non-streaming requests can time out on long generations; `max_tokens` defaults to 4096.
