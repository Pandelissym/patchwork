# 0001. Build the dataset from click, attrs and more-itertools

- **Status:** Accepted
- **Date:** 2026-11-06

## Context

The proposal calls for 50–100 historical bug issues from two or three mid-sized Python repos with
good test suites. Every issue needs free ground truth: the pre-fix commit, the files the fix
changed and, ideally, a test added with the fix. Building per-issue environments is the project's
biggest schedule risk, so the repos need simple dependency setups.

Five pure-Python candidates were mined for issues opened since 2024-01-01:

| Repo | Issues kept |
| --- | --- |
| pallets/click | 57 |
| more-itertools/more-itertools | 34 |
| python-attrs/attrs | 20 |
| marshmallow-code/marshmallow | 13 |
| dateutil/dateutil | 1 |

## Decision

Use **click, more-itertools and attrs**: 111 issues in total, split 79 dev / 32 test.

An issue is kept only if all of these hold:

- It was closed as completed, by exactly one merged PR in the same repo. This uses GitHub's
  `closedByPullRequestsReferences`, so a PR that only mentions the issue doesn't count.
- The fix changes at least one source `.py` file and at least one test file.
- The diff from the merge commit's first parent matches the PR's file list. This drops
  rebase-merged multi-commit PRs, whose base commit can't be recovered reliably.
- The test changes don't call the network.

The split is assigned by hashing the issue id. It stays stable when issues are added, and the
test split only runs with `--milestone`.

## Alternatives considered

- **Keep marshmallow and dateutil.** They add 14 issues but two more environments to build and
  maintain, which is poor value for the setup risk.
- **SWE-bench Lite.** Larger and established, but older issues with a known contamination
  problem. It stays an optional external comparison, as the proposal says.
- **Bigger repos (hundreds of files).** These would make finding the right code harder and more
  interesting, but also make environments slower and riskier to build. See
  [0005](0005-localization-inside-the-agent-loop.md).

## Consequences

- The repos are small (3–19 source files), so finding the right file is easy for any method.
- Some issues are feature requests rather than bugs, for example more-itertools API additions.
  The exact share is unknown because most issues have no maintainer label. They are still
  checkable, but they need a tag so results can be reported for bugs only.
- **Open question:** issues from 2024 onward predate current models' training cutoffs, so a model
  may have seen some fixes. Results should be reported separately for issues opened after the
  model's cutoff.
