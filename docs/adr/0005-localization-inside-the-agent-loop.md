# 0005. Make localization part of the agent loop, not a separate stage

- **Status:** Accepted
- **Date:** 2026-11-09
- **Changes:** proposal stage 2 (Localize), its "file recall@5 ≥ 60%" target and the
  Localization experiment

## Context

The proposal treats localization (ranking the files and functions most likely responsible) as its
own stage, with its own metric and an experiment comparing keyword search, a symbol index,
embeddings and a combination.

The agent always has to find the relevant code. It can't write a failing test or a fix without
it. The question is whether that deserves a separately built and scored stage. On this dataset it
doesn't:

- The repos have 3–19 source files, and more-itertools has only 3. The LLM-free BM25 baseline
  already reaches 97.5% file recall@5 on the dev split. Any method lands near the ceiling, so the
  retrieval experiment would compare four nearly identical numbers.
- Making the metric harder, with function-level ground truth, is real work spent on a step that
  doesn't decide the project's results. Those results are fix rate, escalation precision and cost.

## Decision

- **No standalone localize stage.** The agent finds code with tools inside its loop (search, read
  file) while reproducing and fixing the bug. In the fixed state-machine orchestrator, "find the
  code" can still be an explicit step, but it is a step of the agent, not a scored project stage.
- **Measure it from the traces instead.** The trace already records every file the agent read and
  edited. Comparing those with the files the real fix changed answers "did it look in the right
  place?", which feeds the failure category "localized the wrong file or function".
- **Drop the Localization experiment** and the function-level ground-truth work.
- **Keep the BM25 baseline** and its recall numbers from Phase 1 as a reference. They cost nothing
  to maintain.

## Alternatives considered

- **Keep the stage and add function-level recall.** This gives a harder, more informative metric,
  but it delays the sandbox and reproduction work for a number that doesn't change the headline
  results.
- **Switch to larger repos.** This would make localization a real problem worth its own stage.
  It's also slower and riskier environment setup, the project's biggest schedule risk. Revisit
  if the project is extended.

## Consequences

- Phase 2 of the proposal is gone. The next phase is the Docker sandbox and reproduction.
- The experiments drop from four to three: orchestration, model routing and reproduce-first.
- The search and read tools still matter for cost. An agent that reads whole files when it needs
  one function burns tokens, which shows up in cost per issue rather than in a localization score.
- If the project later moves to large repos, a new ADR should bring localization back as a
  measured stage.
