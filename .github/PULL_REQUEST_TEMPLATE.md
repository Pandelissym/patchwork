## What and why

## Checklist

- [ ] `uv run ruff check . && uv run ruff format --check .` is clean
- [ ] `uv run pytest -m "not llm and not docker and not slow"` passes
- [ ] No real model calls, secrets or tokens in code, tests, fixtures or docs
- [ ] Decisions are recorded in an ADR (new ADR if a decision changed)
- [ ] Any number in docs comes from a committed run
- [ ] Invariants in `CLAUDE.md` still hold
