# Patchwork: an agent that fixes real bugs, or tells you why it couldn't

> **Status: skeleton.** Every result below is a placeholder. No number in this file is real until
> a committed run produced it, and then it is cited with its run id
> ([ADR 0019](adr/0019-write-up-and-limitations-honesty-policy.md)). Replace each `TBD` by running
> the experiments and `patchwork compare`.

## Results

Dev split: 79 issues. Held-out test split: 32 issues, run once at the milestone. Each configuration
is run at least twice; cells show the mean and the range between runs, with counts.

| Configuration | Resolved | Escalated | Escalation precision (upper bound) | Cost / issue | Cost / resolved |
| --- | --- | --- | --- | --- | --- |
| Baseline (BM25 file ranking, no fix) | n/a | n/a | n/a | $0 | n/a |
| State machine, reproduce-first | TBD - run `patchwork compare` | TBD | TBD | TBD | TBD |
| State machine, fix-directly | TBD - run `patchwork compare` | TBD | TBD | TBD | TBD |
| Free-form loop | TBD - run `patchwork compare` | TBD | TBD | TBD | TBD |
| Routed (cheap model for early stages) | TBD - run `patchwork compare` | TBD | TBD | TBD | TBD |

Run ids, model ids, code commit and total spend: TBD.

The one number that exists today is for the free baseline, which only ranks files: file recall@1
79.7% and recall@5 97.5% on the 79 dev issues (README, "Baseline"). It says how easy localization
is on repositories with 3 to 19 source files, not how good any agent is.

## Limitations (read these before the numbers)

- **Contamination is possible.** Issues are from 2024 onward, which limits but does not remove the
  chance that a model saw the issue and its fix in training, and nothing here can prove otherwise.
  Results are reported before and after the model's training cutoff, pre-cutoff numbers are an
  upper bound, and headline claims use the post-cutoff slice (ADR 0016). Treat absolute
  resolution rates as optimistic; trust comparisons between variants more than levels.
- **Escalation precision is an upper bound.** It counts an escalation as correct when the partial
  patch in the working tree did not already resolve the issue
  ([ADR 0011](adr/0011-escalation-rules-and-precision.md)). That does not show the agent could not
  have succeeded with more effort, and escalations on issues the evaluator cannot judge are
  excluded.
- **The pass/fail signal can be forged.** Resolution is judged from a junit report written by the
  repository's own test runner inside a sandbox. An adversarial agent could in principle write a
  test configuration or plugin that emits a passing report. The evaluator applies the agent's
  patch to a fresh sandbox and the agent cannot see the maintainers' tests, which makes this hard
  to do by accident, but it is not proof against intent.
- **The dataset is small.** 111 issues from three pure-Python repositories with fast test suites.
  A difference of a few points is within noise, and nothing here says how the agent would do on
  large or compiled projects.
- **One model family, two orchestrators, one prompt set.** Conclusions about "structure vs
  autonomy" are about these implementations.
- **The demo is hand-picked.** Issues in the demo and the video were chosen after seeing results.
  Draft PRs from the demo are not results.

## What it is

Patchwork takes a GitHub issue and either proposes a verified fix as a draft PR or escalates to a
person with the reason and what it tried. A person reviews every draft PR; the system assists
maintainers and does not replace review.

## Architecture

```mermaid
flowchart LR
    GH[GitHub issue on the demo fork] -->|webhook, HMAC checked| APP[Demo app]
    APP -->|issue text only, history-free snapshot| ORCH[Orchestrator]
    ORCH <-->|tool calls| SBX[Docker sandbox: no network, no credentials]
    ORCH --> LLM[(LLM API)]
    ORCH -->|patch| PR[Draft PR]
    ORCH -->|escalation + evidence| CMT[Issue comment]
    ORCH -.->|every step| TRACE[(JSONL trace)]
    TRACE --> VIEW[Static trace viewer]
```

- **Dataset and harness** ([ADR 0001](adr/0001-dataset-repos-and-selection-rules.md),
  [0002](adr/0002-history-free-repo-snapshots.md)): closed issues fixed by one PR that changed both
  source and tests; agents see only the issue text and a snapshot without git history.
- **Sandbox** ([ADR 0006](adr/0006-docker-sandbox-and-environment-images.md)): per-commit images,
  containers with no network, non-root, resource limits.
- **Reproduction** ([ADR 0007](adr/0007-reproduction-check.md)): a test counts if it fails before
  the real fix and passes after it.
- **Orchestrators** ([ADR 0012](adr/0012-orchestrator-variants.md)): a fixed state machine and a
  free-form loop over the same tools, budget and trace format.
- **Budgets and escalation** ([ADR 0010](adr/0010-budgets-loop-detection-and-tool-errors.md),
  [0011](adr/0011-escalation-rules-and-precision.md)): every run ends as a patch or an escalation
  with a reason code and evidence.
- **Evaluator** ([ADR 0013](adr/0013-resolution-evaluator.md)): resolved means the patch applies,
  passes the agent's test and the maintainers' fail-to-pass tests, and breaks nothing else.
- **Demo app** ([ADR 0017](adr/0017-demo-app-design-and-safety-allowlist.md),
  [0018](adr/0018-github-client-and-app-authentication.md)).

Design changes since the proposal are in the ADR index: no triage stage
([ADR 0004](adr/0004-drop-the-triage-stage.md)) and no separate localization stage
([ADR 0005](adr/0005-localization-inside-the-agent-loop.md)).

## Experiments

| Experiment | Compares | Question | Result |
| --- | --- | --- | --- |
| Orchestration | State machine vs free-form loop | Does structure beat autonomy on reliability and cost? | TBD - run `patchwork compare` |
| Model routing | One strong model vs cheap model for early stages | How much cost can be cut without losing fixes? | TBD - run `patchwork compare` |
| Reproduce-first | Fix directly vs failing test first | Does reproduction raise the fix rate enough to justify its cost? | TBD - run `patchwork compare` |

The localization experiment from the proposal was dropped (ADR 0005). Each configuration runs on
identical issues, at least twice.

## Failure taxonomy

Failed and escalated runs of the headline run are tagged by hand. Categories can be added as
patterns emerge; zero counts are shown.

| Category | Count | Example |
| --- | --- | --- |
| Misread the issue or the expected behaviour | TBD | TBD |
| Localized the wrong file or function | TBD | TBD |
| Reproduction test passed for the wrong reason | TBD | TBD |
| Fix too narrow (passes the new test, misses the cause) | TBD | TBD |
| Fix broke existing behaviour | TBD | TBD |
| Flaky or slow suite misled the agent | TBD | TBD |
| Budget exhausted while making progress | TBD | TBD |
| Other (describe) | TBD | TBD |

## Annotated runs

At least as many failures as successes, each linked to its trace viewer page: TBD.

## What to change next

TBD, driven by the taxonomy counts. Candidate directions from the proposal: a reviewer agent that
critiques patches before the draft PR opens, a test-writer agent, and a planner agent. None is
built, and each would need to show a measured gain over its cost.

## Reproducing

```sh
uv sync
uv run patchwork eval --split dev --solver agent-fsm   # needs Docker and ANTHROPIC_API_KEY; costs money
uv run patchwork view runs/<run-id>
```

The dataset is published in the repository ([dataset.md](dataset.md)).
