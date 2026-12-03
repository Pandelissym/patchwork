# 0012. Two orchestrators over shared tools: a state machine and a free-form loop

- **Status:** Accepted
- **Date:** 2026-12-03

## Context

The first proposed experiment compares "a fixed state machine" with "a free-form agent loop".
That comparison is only fair if everything else is the same: tools, budget, loop detection,
verification, trace format and evaluator. A third requirement is a switch between writing a
failing test first and fixing directly, for the reproduce-first experiment.

## Decision

Both orchestrators live in `patchwork.orchestrate`, take the same `Budget`, `Guard`, sandbox and
trace, and return an `Outcome` ([ADR 0011](0011-escalation-rules-and-precision.md)). They differ
only in who decides the sequence.

**`agent-fsm` (state machine).** Code runs `reproduce -> fix -> verify -> report`:

1. *reproduce* (skipped in `fix-directly` mode): up to three attempts of the reproduce stage, each
   a fresh conversation with a note on what earlier attempts did, ten model calls each, and
   leftovers of a failed attempt deleted. The model may call `escalate` for an ambiguous issue.
   No accepted test after three attempts escalates.
2. *fix*: the fix stage with the accepted test fixed in place and unwritable; the model edits
   source only, and a submission is accepted only if the test passes and no test that passed on
   the unmodified repo fails now.
3. *verify*: the final diff is applied to a brand-new sandbox together with the test files, and
   the checks run again. This guards against diff-generation bugs and state that only existed in
   the working container.
4. *report*: build the `Patch` outcome.

**`agent-loop` (free-form).** One tool-calling conversation with the same tools (read, list,
search, write and edit, run tests) plus `submit_patch` and `escalate`. The model decides when to
explore, write a test, edit or give up. In reproduce-first mode `submit_patch` requires the name
of a test it wrote, and the stage checks that the test *fails with the edits reverted* and passes
with them (the state machine gets that guarantee from its reproduce stage). Write access covers
source files and new `test_*.py` files. It goes through the same independent *verify* and
*report* steps.

Both use the same fix stage code (`stages.fix.fix`) configured differently, so differences in
results come from the sequencing, prompts and reproduction handling, not from different
plumbing. `--mode reproduce-first|fix-directly` applies to both. The CLI selects them with
`--solver agent-fsm|agent-loop`; `--solver agent` remains the phase 3 reproduce-only run and
`baseline` the free BM25 reference. Localization stays inside the agent loops
([ADR 0005](0005-localization-inside-the-agent-loop.md)); the `localize` column in the results
is still the BM25 ranking so rows remain comparable across solvers.

## Alternatives considered

- **A framework (LangGraph or similar).** More dependencies for a graph of four nodes; the
  state machine here is about forty lines of control flow and is easier to trace and test.
- **Make the loop agent call the reproduce stage as a tool.** Blurs the comparison: the model
  would be choosing among scripted sub-agents rather than acting freely.
- **Let the fix stage edit the reproduction test.** An agent could then "fix" a failure by
  weakening its own test. Tests are read-only to the fix stage in the state machine.

## Consequences

- The state machine spends up to 30 of the 40 steps on reproduction in the worst case; if that
  starves the fix stage in practice, the per-attempt cap is the knob.
- In `fix-directly` mode there is no failing test to aim at, so the only gate is "the existing
  suite does not regress". That is the intended contrast for the reproduce-first experiment, and
  also why that mode's results should be read together with the maintainers'-test evaluation.
- The verify step re-runs the suite, adding sandbox time (no model cost) per accepted patch.
