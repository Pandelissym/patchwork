# 0011. Every run ends in a patch or an escalation; how escalation precision is measured

- **Status:** Accepted
- **Date:** 2026-12-03

## Context

The proposal's contract is that a run ends in a proposed fix or an escalation that explains what
was tried, and never fails silently. Its escalation metric is "share of escalations where the
agent truly could not have succeeded". "Truly could not have succeeded" is not directly
observable, so it needs an operational definition, with its limits stated.

## Decision

### Outcome and escalation

`Outcome` is a model that must hold exactly one of `patch` or `escalation` (enforced by a
validator). A patch carries a unified diff of source changes that applies to the base snapshot,
plus the agent's own test files. An `Escalation` carries a reason code, a human summary and
evidence: the stage it stopped in, what was tried (a journal of tool calls), the last test output,
the partial patch in the working tree, and cost so far (steps, tokens, dollars, seconds).

Reason codes and when each fires:

| Code | Fires when |
| --- | --- |
| `no_valid_reproduction` | State machine: three reproduction attempts did not yield a test that fails on the unfixed code. Free-form loop: its named test never failed without the fix. |
| `breaks_existing_tests` | Submissions pass the new test but regress tests that passed before; after three rejected submissions, or when the final independent check finds a regression. |
| `fix_failed` | The model gave up (`escalate: cannot_fix`), kept failing verification for other reasons, stopped using tools, or the final diff did not apply. |
| `ambiguous_issue` | The model declares, through the `escalate` tool, that the expected behaviour is unclear. |
| `budget_exhausted` | A limit in [ADR 0010](0010-budgets-loop-detection-and-tool-errors.md) was reached. |
| `loop_detected` | The loop detector fired. |
| `stage_error` | Any uncaught exception in a stage or the solver, including model API failures after retries. |

The escalation is recorded in the trace (`escalation` event) and the results row. The orchestrators
catch exceptions themselves, and the runner turns a solver that raises anyway into a `stage_error`
escalation, so there is no silent or crashing path. `ambiguous_issue` is model-declared, which
makes it the least trustworthy code; it is measured like all others.

### Prompt injection

The issue text is untrusted. It is truncated, fenced in `<issue>` tags with any closing tag
inside it neutralised (case and spacing insensitive), and every system prompt says to treat it
and the repository as data. The model's only outward actions are the structured `submit_patch`,
`submit_reproduction` and `escalate` tools; tools cannot leave `/workspace`, writes are limited
to source files (fix stage) or `test_*.py` files (reproduction), and the sandbox has no network
or credentials ([ADR 0006](0006-docker-sandbox-and-environment-images.md)). Fencing reduces the
chance that injected instructions are followed; it does not guarantee it, which is why the
sandbox is the actual boundary.

### Escalation precision, operationally

An escalation is **precise** iff, at the moment the agent stopped, the working tree it escalated
from did *not* already hold a patch the evaluator judges resolving
([ADR 0013](0013-resolution-evaluator.md)). The runner evaluates the partial patch of every
escalated run with the same procedure as a submitted patch; an empty partial patch is trivially
not resolving.

`escalation_precision = precise escalations / escalations the evaluator could judge`. Escalations
whose issue the evaluator cannot judge (no fail-to-pass tests, broken ground truth) are counted
separately and excluded from the ratio.

### Limits, stated honestly

- It is an **upper bound** on true precision. It only catches "had the answer and didn't submit".
  An escalation after exploring the wrong file counts as precise even though a better run might
  have succeeded, because we cannot show it would have.
- It is **gameable on its own**: an agent that escalates immediately with no edits scores 100%
  precision. It is only meaningful read together with `resolution_rate` and `escalation_rate`,
  and the summary prints them side by side.
- A partial patch is the state at stop time, so an escalation caused by a false loop or budget
  trigger *before* the model reached the fix is counted precise. Comparing escalation reasons
  across runs, and across solvers on the same issues (an escalation is clearly imprecise if
  another configuration resolves that issue), is a better test; the results rows are structured
  to allow it, and the cross-run comparison belongs to the phase 5 experiments.
- Ambiguity escalations are judged by the same test, so a justified "this issue is unclear"
  looks identical to a lazy one. There is no ground truth for clarity in this dataset.

## Alternatives considered

- **Judge the escalation summary with an LLM.** Costs money and has no ground truth either.
- **Precise iff no run of any configuration resolved it.** Closer to "truly could not have
  succeeded", but needs many paid runs per issue. Kept as the phase 5 refinement, not the default.
- **Count only escalations on issues the evaluator can prove unsolvable.** There is no such
  proof; every dataset issue has a real fix by construction.

## Consequences

- Each escalated row costs up to three extra sandbox runs for evaluation, but no model calls.
- The write-up must quote precision with these caveats and alongside the other two rates.
