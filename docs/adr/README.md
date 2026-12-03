# Architecture decision records

Short records of the design decisions that shape patchwork, and why they were made. Where a
decision changes the [project proposal](../project-description.md), the ADR takes precedence.

| ADR | Decision | Status |
| --- | --- | --- |
| [0001](0001-dataset-repos-and-selection-rules.md) | Dataset: click, attrs and more-itertools, issues fixed by one PR | Accepted |
| [0002](0002-history-free-repo-snapshots.md) | Agents see a history-free snapshot of the repo | Accepted |
| [0003](0003-provider-agnostic-llm-interface.md) | Provider-agnostic LLM interface | Accepted |
| [0004](0004-drop-the-triage-stage.md) | Drop the triage stage | Accepted |
| [0005](0005-localization-inside-the-agent-loop.md) | Localization is part of the agent loop, not a stage | Accepted |
| [0006](0006-docker-sandbox-and-environment-images.md) | Locked-down Docker sandbox, environment image per repo and commit | Accepted |
| [0007](0007-reproduction-check.md) | A reproduction is valid iff it fails before the real fix and passes after | Accepted |
| [0008](0008-anthropic-adapter-and-cost-accounting.md) | Anthropic adapter over httpx, cost from a pricing table | Accepted |
| [0009](0009-static-trace-viewer.md) | Static, self-contained HTML trace viewer | Accepted |
| [0010](0010-budgets-loop-detection-and-tool-errors.md) | One shared hard budget, loop detection, tool-error handling | Accepted |
| [0011](0011-escalation-rules-and-precision.md) | Every run ends in a patch or an escalation; how escalation precision is measured | Accepted |
| [0012](0012-orchestrator-variants.md) | Two orchestrators over shared tools: state machine and free-form loop | Accepted |
| [0013](0013-resolution-evaluator.md) | A patch is resolved iff it passes the maintainers' tests without regressions | Accepted |
| [0014](0014-evaluator-validation-controls.md) | Validate the evaluator with an oracle and no-op controls | Accepted |
| [0015](0015-experiment-framework.md) | Experiments as declarative configs with cached, routed, budget-guarded runs | Accepted |
| [0016](0016-contamination-of-pre-cutoff-issues.md) | How to treat issues that may predate the model's training cutoff | Accepted |
| [0017](0017-demo-app-design-and-safety-allowlist.md) | Demo app: stdlib webhook service that only acts on an allowlisted fork | Accepted |
| [0018](0018-github-client-and-app-authentication.md) | GitHub access is a narrow protocol; App JWT exchanged for a one-repo token | Accepted |
| [0019](0019-write-up-and-limitations-honesty-policy.md) | The write-up reports only measured numbers and states its limits up front | Accepted |

## Adding one

Copy [template.md](template.md) to the next number, e.g. `0020-short-title.md`, and add it to the
table. Don't rewrite an accepted ADR when a decision changes: write a new one and mark the old one
`Superseded by NNNN`.
