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
| 3 | Docker sandbox and reproduction | done ([ADR 0006](docs/adr/0006-docker-sandbox-and-environment-images.md), [0007](docs/adr/0007-reproduction-check.md), [0008](docs/adr/0008-anthropic-adapter-and-cost-accounting.md)) |
| 4 | Fixing, escalation, budgets | done ([ADR 0010](docs/adr/0010-budgets-loop-detection-and-tool-errors.md), [0011](docs/adr/0011-escalation-rules-and-precision.md), [0012](docs/adr/0012-orchestrator-variants.md), [0013](docs/adr/0013-resolution-evaluator.md)) |
| 5 | Experiments | next (the trace viewer is already built, [ADR 0009](docs/adr/0009-static-trace-viewer.md)) |
| 6 | Demo app, write-up, dataset docs | code and docs done; the live demo, video and results are manual ([ADR 0017](docs/adr/0017-demo-app-design-and-safety-allowlist.md), [0018](docs/adr/0018-github-client-and-app-authentication.md), [0019](docs/adr/0019-write-up-and-limitations-honesty-policy.md)) |

## Demo

A GitHub App on a fork turns a labelled issue into a draft PR or an escalation comment. It acts
only on repositories you allowlist, starts in dry-run mode, never merges, and keeps all keys out of
the sandbox. Setup, configuration and replaying historical issues are in [docs/demo.md](docs/demo.md);
the threat model is in [SECURITY.md](SECURITY.md). The write-up skeleton is
[docs/writeup.md](docs/writeup.md) (results are placeholders until runs exist), the dataset is
described in [docs/dataset.md](docs/dataset.md) (`patchwork export-dataset`), and the video outline
is [docs/demo-video-script.md](docs/demo-video-script.md). See [CONTRIBUTING.md](CONTRIBUTING.md).

```sh
uv run patchwork serve                                   # webhook service, dry-run by default
uv run patchwork replay-issue <issue-id> --fork you/repo # prints the plan; --apply writes
```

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
([ADR 0009](docs/adr/0009-static-trace-viewer.md)).

Agents only ever see the issue text and a snapshot of the repo at `base_commit`. The snapshot is a
`git archive` export, so there is no history through which the real fix could leak
([ADR 0002](docs/adr/0002-history-free-repo-snapshots.md)).

### Agent solver (reproduction)

```sh
export ANTHROPIC_API_KEY=...          # ANTHROPIC_BASE_URL is optional
uv run patchwork eval --solver agent --split dev --limit 5 --model claude-sonnet-4-5
```

This calls the Anthropic API, so it costs money. Per issue, the agent gets the issue text and
tools (read, list, search, write or edit test files, run tests) inside a Docker sandbox, and
tries to write a failing pytest test within a step and cost budget. Then the **reproduction
check** runs: the test is valid only if it fails on `base_commit` and passes once the issue's real
fix is applied. The real fix is used by the checker alone and never shown to the agent
([ADR 0007](docs/adr/0007-reproduction-check.md)). Results gain `valid_repro_rate`, per-issue
reproduction details, token counts and cost.

Requirements: a running Docker daemon and network access on first use. The first run for each
repo and commit builds an environment image with the dependencies installed
([ADR 0006](docs/adr/0006-docker-sandbox-and-environment-images.md)); containers then run with no
network, as a non-root user, with CPU, memory, pid and time limits, and are destroyed after each
stage. Clear built images with `docker image prune -a --filter label=patchwork=env`.

### End-to-end solvers (fix and escalate)

```sh
uv run patchwork eval --solver agent-fsm  --split dev --limit 2   # reproduce -> fix -> verify -> report
uv run patchwork eval --solver agent-loop --split dev --limit 2   # one free-form tool-calling loop
uv run patchwork eval --solver agent-fsm --mode fix-directly      # skip the failing-test step
```

These cost money and need Docker and `ANTHROPIC_API_KEY`. Each issue gets one shared hard budget
(`--budget-steps 40`, `--budget-usd 2.0`, `--budget-tokens`, `--budget-seconds 900`;
[ADR 0010](docs/adr/0010-budgets-loop-detection-and-tool-errors.md)). Every run ends as exactly
one of a **patch** or an **escalation** with a reason code and evidence
([ADR 0011](docs/adr/0011-escalation-rules-and-precision.md)); the two orchestrators share tools,
budget and trace format ([ADR 0012](docs/adr/0012-orchestrator-variants.md)).

The evaluator, which alone sees the maintainers' fix and tests, calls a patch resolved if it
applies, passes the agent's own test and the maintainers' fail-to-pass tests, and breaks no other
test ([ADR 0013](docs/adr/0013-resolution-evaluator.md)). Results gain `resolution_rate`,
`escalation_rate`, `escalation_precision` (an upper bound, defined in ADR 0011), cost per issue and
per resolved issue, steps and seconds, and a per-issue outcome column in `summary.md` and the viewer.
`--solver agent` still runs the phase 3 reproduce-only stage.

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

- **Docker sandbox with per-commit environment images.** Dependencies install at build time with
  network; agent code runs with `--network none`, no credentials and no git history.
- **Reproduction is checked against the real fix.** A test counts only if it fails before the fix
  and passes after it, which makes the hardest stage automatically verifiable.

Each decision, with the alternatives and their trade-offs, is in [docs/adr](docs/adr/README.md).

## Development

```sh
uv run pytest                                        # everything
uv run pytest -m "not llm and not docker and not slow"  # what CI runs
uv run ruff check . && uv run ruff format .
```

Test markers: `llm` (real API calls, costs money), `docker` (needs a Docker daemon; builds an
image from PyPI), `slow` (network or long-running). Run `uv run pytest -m docker` and
`uv run pytest -m llm` yourself; neither runs by default in CI. Everything else, including the
whole agent loop, uses `FakeLLM` and a temp-directory `LocalSandbox` that exists for tests only and
is not secure.
