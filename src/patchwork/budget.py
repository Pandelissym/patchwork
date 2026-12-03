"""One hard per-issue budget shared by every stage of a run (ADR 0010).

A ``Budget`` counts model calls ("steps"), tokens, dollars and wall-clock time. Stages call
``check()`` before every model call and after charging its usage; going over a limit raises
``BudgetExceeded``, which the orchestrator turns into an escalation. It is never a crash.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any, Literal

from patchwork.llm import Usage

BudgetKind = Literal["steps", "tokens", "cost", "time"]


class BudgetExceeded(Exception):
    def __init__(self, kind: BudgetKind, used: float, limit: float) -> None:
        self.kind = kind
        self.used = used
        self.limit = limit
        super().__init__(f"budget exhausted: {kind} {used:g} reached the limit of {limit:g}")


class Budget:
    """Hard limits on steps, tokens, dollars and seconds. ``None`` disables a limit."""

    def __init__(
        self,
        *,
        max_steps: int | None = 40,
        max_cost_usd: float | None = 2.0,
        max_tokens: int | None = 2_000_000,
        max_seconds: float | None = 900.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.max_steps = max_steps
        self.max_cost_usd = max_cost_usd
        self.max_tokens = max_tokens
        self.max_seconds = max_seconds
        self.usage = Usage()  # stages accumulate model usage straight into this object
        self.steps = 0
        self._clock = clock
        self._started = clock()

    @property
    def elapsed(self) -> float:
        return self._clock() - self._started

    @property
    def tokens(self) -> int:
        return self.usage.tokens_in + self.usage.tokens_out

    def step(self) -> None:
        """Count one model call."""
        self.steps += 1

    def charge(self, usage: Usage) -> None:
        self.usage.tokens_in += usage.tokens_in
        self.usage.tokens_out += usage.tokens_out
        self.usage.cost_usd += usage.cost_usd

    def exceeded(self, *, include_steps: bool = True) -> BudgetExceeded | None:
        """The first limit that is used up, or ``None``.

        ``include_steps=False`` is for right after a call: its response may still be acted on.
        """
        checks: list[tuple[BudgetKind, float, float | None]] = [
            ("cost", self.usage.cost_usd, self.max_cost_usd),
            ("tokens", self.tokens, self.max_tokens),
            ("time", self.elapsed, self.max_seconds),
        ]
        if include_steps:
            checks.insert(0, ("steps", self.steps, self.max_steps))
        for kind, used, limit in checks:
            if limit is not None and used >= limit:
                return BudgetExceeded(kind, used, limit)
        return None

    def check(self, *, include_steps: bool = True) -> None:
        if (exc := self.exceeded(include_steps=include_steps)) is not None:
            raise exc

    def snapshot(self) -> dict[str, Any]:
        return {
            "steps": self.steps,
            "tokens_in": self.usage.tokens_in,
            "tokens_out": self.usage.tokens_out,
            "cost_usd": round(self.usage.cost_usd, 6),
            "seconds": round(self.elapsed, 3),
        }
