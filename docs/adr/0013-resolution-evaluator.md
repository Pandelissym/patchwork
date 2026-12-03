# 0013. A patch is resolved iff it passes the maintainers' tests without regressions

- **Status:** Accepted
- **Date:** 2026-12-03

## Context

The proposal defines resolution as: the patch passes the agent's test, the maintainers' test and
the existing suite. The dataset stores the maintainers' change as `fix_patch` (source) and
`test_patch` (tests) but not which individual tests matter, so "the maintainers' test" has to be
derived. Only the evaluator may touch this ground truth
([ADR 0007](0007-reproduction-check.md), [ADR 0002](0002-history-free-repo-snapshots.md)).

## Decision

`patchwork.eval.resolution.evaluate_patch` judges a diff in fresh sandboxes on the base snapshot.
It first derives reference tests with two runs:

- *base + `test_patch`*, running the test files the maintainers' PR changed;
- *base + `fix_patch` + `test_patch`*, running the whole suite.

**Fail-to-pass** tests are those in the changed test files that pass with the real fix and did not
pass without it. **Pass-to-pass** tests are all other tests that pass with the real fix. Tests
are identified by JUnit `classname::name`, read from `pytest --junitxml`.

A patch is **resolved** iff, applied to the base commit with `test_patch` on top:

1. it applies;
2. every fail-to-pass test passes;
3. every pass-to-pass test still passes (no regression);
4. the agent's own reproduction test passes, if it wrote one. In `fix-directly` mode there is
   none and the criterion is skipped.

The result records each criterion, counts and the first failing reason. An issue is **not
evaluable** if `test_patch` or `fix_patch` is empty or does not apply, the reference suite
produces no results, or no fail-to-pass test can be identified. Such rows are reported
(`n_unevaluable`) and excluded from `resolution_rate` and precision rather than counted as
failures or successes.

`resolution_rate = resolved shipped patches / evaluable runs` (an escalation is an unresolved
run). `patch_precision = resolved / evaluable patches` is reported next to it because an agent
that ships rarely but correctly and one that ships often and wrongly look the same on the first
number. Escalated runs get the same evaluation of their partial patch, which feeds escalation
precision ([ADR 0011](0011-escalation-rules-and-precision.md)).

## Alternatives considered

- **Run only the maintainers' changed test files.** Faster, but misses regressions elsewhere,
  which the proposal explicitly requires ("existing suite does not regress").
- **SWE-bench-style fixed FAIL_TO_PASS lists from the dataset.** Would need the miner to execute
  every issue's environment up front; deriving them at evaluation time avoids a second dataset
  build, at the price of two extra suite runs per judged issue.
- **Compare the diff to the real fix textually.** Rejects correct fixes that differ from the
  maintainers'.

## Consequences

- Tests that fail identically with and without the real fix (flaky or environment-dependent) are
  in neither set, so they cannot sink or rescue a patch.
- Results come from a JUnit file written by code inside the sandbox. A candidate patch could
  forge it; that is outside the threat model of an offline evaluation of our own agent, but it
  must be closed (read the XML from outside the container, or `docker cp`) before the evaluator
  judges patches from anyone else, for example in the demo app.
- A genuinely different but correct approach to behaviour the maintainers' tests do not cover
  can be judged resolved or not by accident; resolution is a proxy, not a proof of correctness.
- Evaluation costs several suite runs per issue (reference runs, candidate run, plus the
  partial-patch run for escalations) but no model calls.
