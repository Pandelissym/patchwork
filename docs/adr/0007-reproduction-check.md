# 0007. A reproduction is valid iff it fails before the real fix and passes after it

- **Status:** Accepted
- **Date:** 2026-12-03

## Context

The project proposal makes "valid reproduction rate" a headline metric. Whether a test captures
the bug is normally a judgement call, but this dataset has the maintainers' real fix for every
issue, so it can be decided mechanically. The agent must never see that fix
([ADR 0002](0002-history-free-repo-snapshots.md)).

## Decision

`patchwork.eval.repro_check.check_reproduction` takes the agent's test files and the `Issue`, and
decides in two fresh sandboxes:

1. On the base commit plus the test files, the test must **fail**. Pytest exit code 1 only: a
   collection or import error (exit 2), a timeout, or "no tests" is an `error`, not a failure.
2. On the base commit plus `Issue.fix_patch` (the non-test part of the real fix) plus the test
   files, the same test must **pass**.

Both holding makes it valid. The result records both outcomes, the reason it is invalid if it is,
and truncated pytest output. A `fix_patch` that does not apply, a missing test, or a test file
that is not a test file make the reproduction invalid with that reason rather than raising.

Supporting rules:

- The solver receives a `Task`; `fix_patch` is only read here.
- The reproduce tools can only write Python test files (a `tests/` directory or `test_*.py`),
  never `conftest.py`, which runs implicitly and could patch the code under test. The checker
  re-validates this.
- The stage only accepts a submission after running it itself and seeing it fail, so the model's
  claim about its own test is never trusted.
- The runner records the reproduce and check results in the issue's row. A stage that raises is
  recorded under `errors` and counts as an attempted, not valid, reproduction.
  `valid_repro_rate` is valid / attempted.

## Alternatives considered

- **Accept any test that fails on base.** Cheap, but it rewards tests that fail for unrelated
  reasons such as a typo, which is what the proposal's "passed for the wrong reason" failure mode
  warns about.
- **Run the project's own `test_patch` instead.** That measures whether the agent found the
  maintainers' test, not whether its own test is a reproduction.
- **An LLM judge of the failure message.** Costs money, is unverifiable, and is unnecessary when
  ground truth exists.

## Consequences

- The check is necessary but not sufficient. A test can fail on base and pass after the fix while
  still asserting something other than the issue's complaint, for example a side effect of the
  same patch. Traces and the stored pytest output allow spot checks, and the escalation rules in
  later phases should not treat a valid reproduction as proof of understanding.
- A test can also be "valid" by inspecting the patch's side effects (for example asserting that a
  source file changed). Writes are limited to `test_*.py` files and the fix patch is never left
  inside a container, but a no-op-patch control run would close this fully and is future work.
- It needs two sandboxes per issue, so it adds Docker time but no model cost.
- It requires `fix_patch` to apply to the base snapshot; the miner produced it from the same
  commits, and any exception is recorded per issue.
