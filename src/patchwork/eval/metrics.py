"""Pure metric functions. Inputs are plain values so they are trivial to test."""

from __future__ import annotations

from collections.abc import Iterable, Sequence


def hit_at_k(ranked: Sequence[str], gold: Iterable[str], k: int) -> bool:
    """Whether any file changed by the real fix is in the top ``k``."""
    return bool(set(ranked[:k]) & set(gold))


def mean(values: Iterable[float | bool]) -> float | None:
    vals = [float(v) for v in values]
    return sum(vals) / len(vals) if vals else None
