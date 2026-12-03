# Contributing

Thanks for looking. This is a research project with a small scope, so please open an issue before
a large change.

## Setup

```sh
uv sync
uv run pre-commit install
```

Python 3.14 and [uv](https://docs.astral.sh/uv/) are required.

## Before you open a PR

```sh
uv run ruff check . && uv run ruff format .
uv run pytest -m "not llm and not docker and not slow"    # what CI runs; fully offline
```

- **No paid calls in tests.** Use `FakeLLM`. Tests marked `llm` (real API) and `docker` (needs a
  daemon) are run by hand and are not in CI. Network tests are marked `slow`.
- **Invariants** (see `CLAUDE.md`): solvers get a `Task`, never an `Issue`; agents work on
  `RepoCache.export()` snapshots, never a clone with history; the `test` split runs only with
  `--milestone`; a failing stage is recorded in the result row and never crashes the run; extend
  `TraceEvent` rather than forking it.
- **Decisions go in ADRs** (`docs/adr/template.md`). Don't rewrite an accepted one: add a new ADR
  that supersedes it and update the index.
- **Don't invent numbers.** Results in docs must come from a committed run ([ADR 0019](docs/adr/0019-write-up-and-limitations-honesty-policy.md)).
- **Commits:** small, conventional (`feat(scope): ...`, `fix: ...`, `docs: ...`).

## Security

Changes to the sandbox, the demo app or anything that handles issue text deserve extra care; read
[SECURITY.md](SECURITY.md). Report vulnerabilities privately.
