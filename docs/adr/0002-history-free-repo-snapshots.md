# 0002. Give agents a history-free snapshot of the repo

- **Status:** Accepted
- **Date:** 2026-11-06

## Context

For each issue, the agent must work on the repo as it was just before the fix. The obvious
approach is a git worktree checked out at the pre-fix commit. A worktree's `.git` still points at
the full clone, though, and the clone contains every later commit, including the real fix. An
agent with shell access could run `git log --all` or `git show` and read the answer, which would
make every result meaningless.

## Decision

Agents only ever get a plain `git archive` export of the pre-fix commit, with no `.git`
directory. Exports are cached under `.cache/snapshots/`. The bare clones in `.cache/repos/` are
used only by the miner and the harness, never mounted into an agent's sandbox.

## Alternatives considered

- **Worktree plus a rule telling the agent not to use git history.** That relies on the model
  obeying an instruction, and issue text can contain instructions that override it.
- **Shallow clone at the pre-fix commit.** This works too, but a later `git fetch` inside the
  sandbox could still pull the fix. The sandbox has no network, so the risk is small, but an
  export removes it entirely.

## Consequences

- The agent can't use `git diff` against the original code. When the fix stage is built, the
  harness will compute the agent's patch by diffing its working copy against the export.
- A test checks that snapshots contain no `.git` directory, so a regression here fails CI.
