# 0015. Experiments as declarative configs, with cached, routed, budget-guarded runs

- **Status:** Accepted
- **Date:** 2026-12-03

## Context

The proposal ends in three controlled comparisons (the fourth, localization, was dropped in
[ADR 0005](0005-localization-inside-the-agent-loop.md)): orchestration, model routing and
reproduce-first. Each runs every configuration on the same issues at least twice, because agent
results are noisy, and reports resolution rate, cost per issue and the failure mix. The runs are
paid, can be interrupted, and the proposal's controls ask for cached model responses, routing to
cheaper models and an enforced spending cap. This phase builds the tooling; the paid runs are the
user's to execute.

## Decision

**Configs.** An experiment is `experiments/<name>.toml`: a question, a split, repeats (default 2),
a `[models]` table of roles (`strong`, `cheap`) mapped to model ids, a default `[budget]`, and one
`[[arm]]` per configuration (solver, mode, model, optional `reproduce_model`, optional budget).
Unknown keys are errors. Three are shipped: `orchestration` (`agent-fsm` vs `agent-loop`),
`model-routing` (strong everywhere vs a cheap model for the reproduce stage) and `reproduce-first`
(`reproduce-first` vs `fix-directly`).

**Runner.** `patchwork experiment <config>` selects the issues once, then runs every arm for every
repeat over exactly those issues, interleaved (arm A rep 0, arm B rep 0, arm A rep 1, ...), so an
early stop still leaves arms comparable. Each run is an ordinary `run_eval` directory,
`experiments/<name>/<arm>-<rep>/`, so `patchwork view` and `show` work on it. `experiment.json`
records what was planned and `spend.json` the dollars billed so far; resuming under a different
set of arms, issues or models is refused rather than mixed. The test split needs `--milestone`,
checked in the CLI and again in the library.

**Resumable.** `run_eval` appends each finished issue to `rows.jsonl`. Re-running skips finished
issues and finished runs. An issue interrupted mid-way is run again with a fresh trace.

**Response cache.** `CachingLLM` wraps any `LLMClient`, keyed by a hash of messages, model, tools,
settings and a salt, stored one file per key (atomic writes; a corrupt entry is a counted miss;
errors are never cached). The salt is `<experiment>/<arm>-<rep>`, because repeats must stay
independent samples: with a shared key the second repeat would replay the first and the spread
would be zero. The cache therefore saves money on resuming and re-running a run, not across
repeats. A hit returns the recorded usage, so reported cost is what the run costs without the
cache, while `MeteredLLM` (placed inside the cache) counts only calls that reached the provider.

**Model routing.** `RoutingLLM` rewrites a role to its model id before the call (so cache keys and
traces carry real ids) and tallies usage per model. Stages ask for roles through the orchestrator
config: `model` for fixing, `reproduce_model` for the reproduce stage. Cost per model comes from
the traces in `patchwork compare`. Two limits: tools never call a model in this system, so there
is nothing to route there; and `agent-loop` is one agent, so it has no stage boundary to route
on (a config that asks for it is rejected). Routing "triage and localization" in the proposal
becomes routing the reproduce stage, since those stages no longer exist (ADRs 0004, 0005).

**Spending guard.** `--max-total-usd` (on `eval` and `experiment`) is checked before every issue:
the run stops, cleanly and recorded in `config.stopped` and the summary, if billed spend plus that
issue's whole per-issue cap could pass the limit. Spend therefore stays under the limit up to the
one in-flight call that ADR 0010 already allows past a per-issue limit. For experiments the total
is cumulative across sessions. The guard is never raised from inside a stage, because that would
turn a spending stop into a `stage_error` in the data. `--dry-run` prints issues x arms x repeats
and the worst case, which is the sum of per-issue caps; it is a bound, not a forecast.

**Shared arms.** An arm may set `reuse = "<experiment>/<arm>"` instead of running. It is accepted
only if the other experiment was run on the same issues with the same settings and resolved
models; `compare` then reads those runs under this experiment's arm name. The baseline
(`agent-fsm`, reproduce-first, strong model) is identical in all three experiments, so it runs
once, which cuts about a third of the paid runs.

**Report.** `patchwork compare <experiment>` writes a markdown report: per arm, resolution rate,
cost per issue, cost per resolved issue, escalation precision and escalation rate as mean ±
sample standard deviation over repeats (just the value, labelled, for one run), a per-run table,
cost by model and the failure mix. Incomplete runs are flagged.

**Failure taxonomy.** The proposal's seven categories are an enum, extended with four the runs
force: `stuck_in_loop`, `unnecessary_escalation` (escalated while holding a resolving patch),
`infrastructure` (stage error, or the evaluator could not judge) and `unclassified`. An
auto-tagger suggests a category and a confidence from the result row (the escalation reason,
which criterion of the evaluator failed, whether the patch touched the fixed files, whether the
reproduction was valid). It is a heuristic and is labelled "suggested" everywhere. Manual tags in
`experiments/<name>.failures.toml` (`[[tag]]` with `issue`, `category`, optional `arm`, `rep`,
`note`) override it; the most specific tag wins, and an unknown category is an error. The
suggestion is stored on each result row (the viewer shows it) and counted in the run metrics; the
compare report counts the effective tags and shows how many are manual.

## Alternatives considered

- **A python script per experiment.** Quicker to write, but not reviewable as a design and
  harder to rerun identically.
- **A cache shared by all runs.** More savings, but it destroys the independence of repeats.
- **Raise a spending exception inside the model call.** Stops sooner, but the stage would catch
  it as a failure and record a bogus `stage_error` row.
- **Run the baseline arm in every experiment.** Simplest; costs a third more and yields three
  slightly different baselines for the same configuration. Reuse is stricter and cheaper.
- **Tag failures only by hand.** The proposal's wording. Kept as the override, but counts per
  category need a first pass over about 100 failed runs, which heuristics provide.

## Consequences

- The paid runs are `patchwork experiment ...` commands; nothing here spends money by itself, and
  the default test suite stays offline (fake clients, local sandbox).
- Routing the reproduce stage only helps in `reproduce-first` mode and only for `agent-fsm`.
- Cost per resolved issue is the mean of per-repeat ratios; it is `n/a` for a repeat with no
  resolved issue and is skipped in the mean.
- Standard deviation over two repeats is a crude spread. It shows that results are noisy; it does
  not support significance claims.
- Suggested failure tags will be wrong sometimes (a "fix_too_narrow" can be a misread issue).
  The counts in the write-up should come after the manual pass.
