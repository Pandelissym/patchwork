# 0003. Use a provider-agnostic LLM interface

- **Status:** Accepted
- **Date:** 2026-11-06

## Context

The model-routing experiment compares one strong model everywhere against a cheaper model for
some steps. Other providers or local models may be worth trying later. Tests must never make paid
API calls.

## Decision

All model calls go through one `LLMClient` protocol (`patchwork.llm`). It takes messages, tools
and settings, and returns text, tool calls and token usage with cost. Anthropic is the first
adapter. `FakeLLM` replays scripted responses for tests, and real-API tests are marked `llm` and
excluded from CI.

## Alternatives considered

- **Call the Anthropic SDK directly.** Simpler at first, but it puts provider details all over
  the orchestrator and makes the routing experiment harder.
- **A third-party abstraction (LiteLLM, LangChain).** More providers for free, but another
  dependency between us and exact token and cost accounting, which the trace log depends on.

## Consequences

- Every adapter must report tokens and cost in the same shape, so budgets and traces work the same
  across providers.
- Provider-specific features, such as prompt caching, need an explicit place in the interface
  when they are added.
