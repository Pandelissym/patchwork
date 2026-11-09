# 0004. Drop the triage stage

- **Status:** Accepted
- **Date:** 2026-11-06
- **Changes:** proposal stage 1 (Triage) and its "label accuracy ≥ 80%" target

## Context

The proposal's first stage classifies each issue as a bug, feature, question or duplicate, and
scores it against maintainer labels. Two facts about the dataset ([0001](0001-dataset-repos-and-selection-rules.md))
make that score meaningless:

- Every issue was selected *because* a merged PR fixed it with tests. Questions and duplicates are
  excluded by construction, so a classifier has almost nothing to tell apart.
- Only 11 of the 79 dev issues carry a maintainer label that maps to a category at all.

The LLM-free baseline, which labels everything a bug, scored 72.7% on those 11 issues. That shows
the data, not any skill.

## Decision

Remove triage as a stage. The `Solver` protocol, runner, results and dataset no longer have
triage or category fields. Raw maintainer labels stay in the dataset.

The one triage judgement that matters for this project is kept in another form: *is the expected
behavior clear enough to attempt a fix?* It becomes an escalation rule (Phase 4), scored by
escalation precision like every other reason to give up.

## Alternatives considered

- **Hand-label all 111 issues.** That fixes the sparse labels but not the missing negatives: the
  classifier would still only ever see fixed issues.
- **Build a second, unfiltered issue set for triage.** That measures it properly, but it's a new
  dataset for the least interesting stage, and it competes with the stages that carry the
  project's results.

## Consequences

- Phase 2 of the proposal loses half its scope. See [0005](0005-localization-inside-the-agent-loop.md)
  for the other half.
- The write-up should say plainly that triage was dropped and why. That is evidence of the
  evaluation discipline the project is meant to show.
