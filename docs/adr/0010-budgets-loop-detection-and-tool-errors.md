# 0010. One shared hard budget, loop detection and tool-error handling

- **Status:** Accepted
- **Date:** 2026-12-03

## Context

The proposal requires hard per-issue limits (steps, tokens, dollars), loop detection and sane tool
error handling, and says hitting a limit must escalate rather than crash. Phase 3 had a per-stage
step cap and an optional dollar cap inside the reproduce stage only. Phase 4 adds a fix stage and
two orchestrators, so limits have to hold across stages, not within each one.

## Decision

**One `Budget` object per issue**, created by the solver and passed to every stage.

- It counts model calls (`steps`), tokens in and out, dollars and wall-clock seconds, with
  defaults of 40 steps, $2, 2M tokens and 15 minutes. Any limit can be `None`. The CLI exposes
  `--budget-steps`, `--budget-usd`, `--budget-tokens` and `--budget-seconds`.
- Every model call goes through `stages.turn.llm_turn`, which calls `budget.check()` first and
  charges the response's usage afterwards. A limit that is used up raises `BudgetExceeded`;
  stages catch it and return a status, and the orchestrator turns that into an escalation with
  reason `budget_exhausted`. It is never an uncaught exception.
- The check is *before* the call, so a run can overshoot a dollar or token limit by at most the
  one call already in flight (a few cents at the 4096-token response cap). The step limit is
  exact. Wall-clock time is only checked between model calls; a single test run is separately
  bounded by its own timeout (120 s per run, 600 s per full suite), so a run can overrun the time
  limit by about that much.
- The older per-stage `max_steps` stays as a local guard (for example 10 steps per reproduction
  attempt); the shared budget is the hard limit.

**Loop detection** (`patchwork.loops.LoopDetector`) watches every tool call through an observer
hook on `ToolSet` and raises `LoopDetected`, which stages return as a status and the orchestrator
turns into a `loop_detected` escalation. Three signals:

1. *Repeat*: the same tool call with the same arguments three times with no file change in
   between. Re-running tests after an edit is not a repeat; doing it twice without editing is.
   Rejected `submit_*` calls count too, so an agent resubmitting the same thing is caught.
2. *Undo*: a file edit that restores a content the file already had, twice (a single revert is
   tolerated, since exploring and backing out is normal).
3. *No progress*: 20 consecutive tool calls that neither changed a file nor changed the test
   result. Test results are compared after stripping timings, addresses and temp paths. Each
   stage starts with a fresh window.

**Tool errors.** Tools already return readable errors to the model instead of raising. Phase 4
adds: transient sandbox failures (`SandboxError` from a flaky `docker exec`, but never a path
escape or a model mistake) are retried three times with exponential backoff (0.5 s, 1 s) before
the model sees "the sandbox failed, not caused by your arguments"; the retry count goes in the
trace event (`retries`); and every structured tool call, including the terminal `submit_*` and
`escalate` tools, is validated against its JSON schema (types, required fields, unknown keys and
enums) with a message naming the problem. Model-API retries stay in the Anthropic adapter
([ADR 0008](0008-anthropic-adapter-and-cost-accounting.md)).

## Alternatives considered

- **Per-stage budgets only.** Simple, but three stages at $0.50 each can still total more than
  the issue is worth, and the two orchestrators would each need their own accounting.
- **Hard-kill mid-call at the limit.** Needs streaming or cancellation support in every adapter
  for a gain of cents; overshoot by one call is the honest, cheap trade.
- **LLM-judged "is the agent stuck".** Costs money and is itself unreliable; the three
  mechanical signals are free and testable.
- **A tighter no-progress window.** Exploring an unfamiliar repo legitimately takes many reads
  before the first edit; 20 is an untested starting point to tune on dev traces.

## Consequences

- Every stage takes a `Budget` and a `Guard` (detector plus evidence journal); the standalone
  `agent` solver builds a dollar-only budget so it behaves as before.
- Thresholds (3 repeats, 2 undos, 20 idle calls) are guesses. They should be re-tuned from dev
  traces; a false positive shows up as a `loop_detected` escalation that an evaluator would have
  judged imprecise ([ADR 0011](0011-escalation-rules-and-precision.md)).
