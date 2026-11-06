# patchwork

An agent that fixes real bugs, or tells you why it couldn't.

Patchwork takes a GitHub bug report and either produces a verified fix or escalates it to a human
with a summary of what it tried. It is measured on historical issues from open-source Python repos
whose real fixes are known. See [the project proposal](docs/project-description.md) for the full
design.

## Status

| Phase | What | State |
| --- | --- | --- |
| 1 | Dataset, eval harness, trace format | done |
| 2 | LLM localization | next |
| 3 | Docker sandbox and reproduction | planned |
| 4 | Fixing, escalation, budgets | planned |
| 5 | Experiments and trace viewer | planned |
| 6 | Demo app and write-up | planned |

## Setup

Requires [uv](https://docs.astral.sh/uv/) and Python 3.14.

```sh
uv sync
uv run pre-commit install
```

## Dataset

`data/issues/*.jsonl` holds 111 closed issues from
[click](https://github.com/pallets/click), [attrs](https://github.com/python-attrs/attrs) and
[more-itertools](https://github.com/more-itertools/more-itertools). Each was opened in 2024 or
later and closed by a single merged PR that changed both source and tests. Every record carries:

- the issue text and maintainer labels
- the pre-fix commit (`base_commit`) and the fix commit
- the source files the fix changed, which are the ground truth for localization
- the fix and the test changes as separate patches

About 30% of issues are assigned to a held-out `test` split by hashing the issue id.

To rebuild or extend the dataset (needs `GITHUB_TOKEN` or a logged-in `gh`; read-only and free):

```sh
uv run patchwork mine                       # every repo in data/repos.toml
uv run patchwork mine --repo pallets/click  # just one
uv run patchwork split                      # print dev/test counts
```

## Evaluation

```sh
uv run patchwork eval --split dev --limit 10   # quick run on 10 dev issues
uv run patchwork eval --split dev              # whole dev split
uv run patchwork eval --split test --milestone # held-out set, milestones only
uv run patchwork show runs/<run-id>
```

Each run writes `runs/<run-id>/`:

- `results.json`: config, aggregate metrics and one row per issue
- `summary.md`: the same results as readable tables
- `traces/<issue>.jsonl`: one structured event per step (stage, model, tool call, tokens, cost,
  duration)

Agents only ever see the issue text and a snapshot of the repo at `base_commit`. The snapshot is a
`git archive` export, so there is no history through which the real fix could leak.

### Baseline (no LLM)

`--solver baseline` ranks source files with BM25 over the issue text. The LLM localizer has to
beat it.

| Metric (dev split, 79 issues) | Baseline |
| --- | --- |
| File recall@1 | 79.7% |
| File recall@5 | 97.5% |

These repos have between 3 and 19 source files, so file-level recall@5 is close to guaranteed. A
finer-grained localization metric (function-level) is planned before LLM localization is compared
against this baseline.

### Why there is no triage stage

The proposal included a triage stage (bug / feature / question / duplicate). It was dropped. Every
issue in the dataset was selected because a merged PR fixed it with tests, so questions and
duplicates are excluded by construction, and only 11 of 79 dev issues carry a usable maintainer
label. A label-accuracy score on this set would not measure anything. The one triage decision
that matters, whether the expected behavior is clear enough to attempt a fix, becomes an
escalation rule in Phase 4 and is scored by escalation precision.

## Development

```sh
uv run pytest                                        # everything
uv run pytest -m "not llm and not docker and not slow"  # what CI runs
uv run ruff check . && uv run ruff format .
```

Test markers: `llm` (real API calls, costs money), `docker` (needs a Docker daemon), `slow`
(network or long-running).
