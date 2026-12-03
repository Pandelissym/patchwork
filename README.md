# patchwork

An agent that fixes real bugs, or tells you why it couldn't.

Patchwork takes a GitHub bug report and either produces a verified fix or escalates it to a human
with a summary of what it tried. It is measured on historical issues from open-source Python repos
whose real fixes are known. See [the project proposal](docs/project-description.md) for the
original design, and the [architecture decision records](docs/adr/README.md) for what has changed
since and why.

## Status

| Phase | What | State |
| --- | --- | --- |
| 1 | Dataset, eval harness, trace format | done |
| 2 | Triage and localization | dropped as stages ([ADR 0004](docs/adr/0004-drop-the-triage-stage.md), [ADR 0005](docs/adr/0005-localization-inside-the-agent-loop.md)) |
| 3 | Docker sandbox and reproduction | next |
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
- the source files the fix changed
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

To browse a run, `uv run patchwork view runs/<run-id>` writes `runs/<run-id>/viewer.html`, one
self-contained file (no server or network) with the run overview, a per-issue timeline by stage,
diffs, test output and token, cost and duration totals. Open it in a browser
([ADR 0006](docs/adr/0006-static-trace-viewer.md)).

Agents only ever see the issue text and a snapshot of the repo at `base_commit`. The snapshot is a
`git archive` export, so there is no history through which the real fix could leak
([ADR 0002](docs/adr/0002-history-free-repo-snapshots.md)).

### Baseline (no LLM)

`--solver baseline` ranks source files with BM25 over the issue text. It is kept as a reference
point.

| Metric (dev split, 79 issues) | Baseline |
| --- | --- |
| File recall@1 | 79.7% |
| File recall@5 | 97.5% |

These repos have between 3 and 19 source files, so finding the right file is easy for any method.
That is why localization is part of the agent's loop rather than a separately scored stage. Whether
the agent looked in the right place is measured from its traces instead
([ADR 0005](docs/adr/0005-localization-inside-the-agent-loop.md)).

## Design decisions

The main changes from the proposal so far:

- **No triage stage.** The dataset only contains fixed issues, so a bug/feature/question
  classifier can't be scored meaningfully on it. Deciding whether an issue is clear enough to
  attempt becomes an escalation rule instead.
- **No separate localization stage.** The agent finds the code with search and read tools while
  reproducing and fixing. The localization experiment is dropped, which leaves three experiments:
  orchestration, model routing and reproduce-first.

Each decision, with the alternatives and their trade-offs, is in [docs/adr](docs/adr/README.md).

## Development

```sh
uv run pytest                                        # everything
uv run pytest -m "not llm and not docker and not slow"  # what CI runs
uv run ruff check . && uv run ruff format .
```

Test markers: `llm` (real API calls, costs money), `docker` (needs a Docker daemon), `slow`
(network or long-running).
