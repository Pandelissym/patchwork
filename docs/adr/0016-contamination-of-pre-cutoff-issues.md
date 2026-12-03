# 0016. How to treat issues that may predate the model's training cutoff

- **Status:** Accepted (owner approved option 3 on 2026-12-03)
- **Date:** 2026-12-03

## Context

The proposal lists "model memorized fixes" as a risk and says to prefer issues opened after
training cutoffs. The dataset ([ADR 0001](0001-dataset-repos-and-selection-rules.md)) holds every
qualifying issue opened since 2024-01-01 in three public repos, so part of it was certainly
public, with its fix merged, before the evaluated model was trained. A model that has seen the
issue and its fix can score well by recall rather than by debugging, which would inflate every
number in the write-up.

What the data looks like (by the issue's `created_at`):

| Opened | dev | test |
| --- | --- | --- |
| 2024 H1 | 14 | 8 |
| 2024 H2 | 15 | 9 |
| 2025 H1 | 9 | 5 |
| 2025 H2 | 15 | 6 |
| 2026 H1 | 15 | 1 |
| 2026 H2 | 11 | 3 |

So 24 of the 32 test issues are from 2025 or earlier; 15 are from 2025-01-01 onward and 12 from
2025-06-01 onward. The right cutoff date is the evaluated model's own training-data cutoff, which
the provider states and which should be checked at run time; it is not recorded here because the
agent can run with any priced model.

Contamination is not all or nothing: the issue text, the fix PR and the test change can each be
in training data, and a repo like click is in it as a whole regardless of any one issue.

## Options

1. **Do nothing; disclose.** Run on all issues and state the risk in the write-up. Cheapest, and
   keeps n = 32. Every number could be inflated by an unknown amount, and a reader cannot tell.
2. **Filter to post-cutoff issues.** Evaluate only issues opened after the cutoff. The cleanest
   claim, but it shrinks the test split sharply (12 issues at a mid-2025 cutoff), which makes
   differences between arms hard to detect with 2 repeats.
3. **Run everything and report both subsets.** Keep all issues, but report each metric before and
   after the cutoff. If resolution is much higher before it, that is evidence of contamination, and
   it costs nothing extra. The subsets are small, so the comparison is noisy.
4. **Probe for memorization.** Ask the model, without repo access, to recite the fix or the test
   for pre-cutoff issues, and drop or flag the ones it can. Direct evidence per issue, but it
   costs API calls and a miss does not prove the issue is clean.
5. **Extend the dataset forward.** Re-mine later issues (the miner takes `--since`) or add repos
   to grow the post-cutoff pool until option 2 has enough issues. Best long-run answer; costs
   evaluation setup time, and new repos are what the proposal calls its biggest risk.

Options combine: 3 now, plus 5 if the gap is large, is a natural path.

## Decision

Option 3 now, with option 5 as the follow-up if the gap is large.

- Run on all issues and report every metric before and after the evaluated model's training
  cutoff (`patchwork compare --cutoff`). The cutoff is the provider's stated date, checked at run
  time and written down in the write-up.
- Pre-cutoff numbers are an upper bound and are labelled that way. Headline claims use the
  post-cutoff slice, even though it is small and noisy.
- The dataset is published in full. The issues, fixes and tests are already public upstream, so
  publishing adds little contamination risk beyond what already exists. A benchmark canary string
  in the dataset docs asks training-set filters to exclude it.
- If the pre/post gap is large, re-mine later issues (option 5) before drawing conclusions.

What the code does:

- `patchwork eval` and `patchwork experiment` accept `--created-after YYYY-MM-DD`, a neutral
  filter on `Issue.created_at` (inclusive). It is recorded in the run's config.
- Every result row carries the issue's `created_at`, and `patchwork compare --cutoff YYYY-MM-DD`
  (repeatable) adds a table of resolution rate before and on/after each cutoff, with the number of
  judged issues in each, for every arm.

Neither changes which issues a default run uses.

## Consequences

- Whichever option is chosen, the data needed (creation dates per row) is already being recorded
  by every run, so the analysis can be redone after the fact.
- Choosing option 2 or 5 before the test-split runs avoids spending on issues that will later be
  discarded; choosing 1 or 3 does not need any further work.
- If the choice is made after the paid runs, only options 1 and 3 remain free.
