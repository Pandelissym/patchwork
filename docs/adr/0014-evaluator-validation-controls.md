# 0014. Validate the evaluator with an oracle and a no-op control, and what that found

- **Status:** Accepted
- **Date:** 2026-12-03

## Context

Every metric in the experiments rests on the Phase 4 evaluator
([ADR 0013](0013-resolution-evaluator.md)): fail-to-pass and pass-to-pass tests are identified
by running the suite in Docker with and without the maintainers' fix and matching test ids from
pytest's JUnit XML. It had only been tested against a toy project. [ADR 0007](0007-reproduction-check.md)
also left open that a test can be "valid" by looking at the patch's side effects, which a no-op
control would catch. Before spending on agents, the evaluator should be shown to accept the real
fix and reject a patch that does nothing.

## Decision

Three free, evaluator-side control solvers (`--solver oracle|noop|noop-empty`):

- `oracle` submits the issue's real `fix_patch`. It reads ground truth, so it is a test tool for
  the evaluator, never an agent; it is built from the `Issue` list outside the solver contract,
  and it is subject to the same `--milestone` gate on the test split as every solver.
- `noop` submits a patch that applies but changes nothing (a comment appended to the first fixed
  file). `noop-empty` submits an empty patch.

An evaluator is acceptable if the oracle resolves every issue it can judge and the controls
resolve none. Issues with no identifiable fail-to-pass test are reported as unjudged (excluded
from rates), not as failures.

## Findings (real Docker, dev split)

Oracle on the first 20 dev issues in the run's deterministic order (the run was stopped there for time):
17 judged and **17 resolved (100%)**, 3 unjudged, 0 evaluator errors. noop on 4 judgeable issues
across the three repos: 0 resolved (all "N of N fail-to-pass tests still fail"); noop-empty on 2:
0 resolved ("no patch"). The oracle's first pass over 6 issues resolved only 4, which exposed
these bugs, all fixed:

1. **Newest pytest vs repo warning filters.** The image installs the latest pytest; repos with
   `filterwarnings = error` (click) then abort at collection on a new pytest deprecation, so the
   whole suite reported nothing. Docker sandboxes now run pytest with `-p no:warnings`.
2. **One bad module hid every result.** Collection errors aborted the run. `run_suite` now passes
   `--continue-on-collection-errors` and treats a repeated test id as failed if any entry failed.
3. **`less` missing from the image.** click's pager tests failed and corrupted pytest's capture
   for later tests in `test_utils.py`, hiding the target tests. `less` is installed
   (`RECIPE_VERSION` 2, so images rebuild).
4. **Targeted vs full runs differ.** The "before" run executed only the changed test files; the
   same file behaves differently alone than inside the full suite. Both references are now full
   suites.
5. The CLI labelled unjudged patches "unresolved"; it now says "unjudged".

Unjudged issues (3 of 20): `click-2986` (the test change is a refactor that passes before the
fix too), `attrs-1450` (the new tests only run on Python 3.14; the sandbox uses 3.12) and
`more-itertools-813` (no test fails before the fix). They are dataset-quality limits, roughly
15% of the sample. Over the whole dataset the count is not known; run `--solver oracle` on a
split to list them. Evaluations report `n_unevaluable` per run.

Suite wall-clock (gold run, seconds; each evaluated patch runs three suites, so budget about
3x): click median 2.6, max 4.1 (about 1,500 tests); attrs median 15, max 17 (about 1,400);
more-itertools median 20, max 21 (about 700). The default 600 s suite timeout is far above any of
them. A suite that times out is reported as `timeout` with no parsed results, which makes the
issue unjudged ("produced no results"); tested in Docker with a sleeping test.

Docker tests (`docker` + `slow`): oracle resolves and no-op/empty/garbage patches do not, the
suite timeout fires, and a broken module no longer hides others.

## Alternatives considered

- **Trust the evaluator from the toy project.** The bugs above only appear on real repos.
- **Targeted runs for speed.** They are cheaper but give different answers than the full suite.
- **Pin an older pytest per repo.** More faithful to each repo but needs per-repo knowledge;
  disabling the warnings plugin is uniform.

## Consequences

- Experiment numbers should be read together with `n_unevaluable`; about one issue in seven
  never counts.
- With the warnings plugin off, a test that asserts on warnings via `pytest.warns` still works,
  but a repo relying on `filterwarnings = error` to fail tests will not fail on warnings.
- Images from before this change are stale and rebuild on first use.
- Evaluation takes about three suite runs per patch plus container start-up; for these repos
  that is seconds to a minute, small next to model latency.
- Closes the ADR 0007 gap for the evaluator: a no-op patch resolves nothing. The reproduction
  check itself still has no no-op control.
