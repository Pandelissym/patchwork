"""Retry transient failures with exponential backoff."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import TypeVar

T = TypeVar("T")


def retry[T](
    fn: Callable[[], T],
    *,
    retry_on: tuple[type[BaseException], ...],
    attempts: int = 3,
    base_delay: float = 0.5,
    sleep: Callable[[float], None] = time.sleep,
    never_retry: tuple[type[BaseException], ...] = (),
    on_retry: Callable[[int, BaseException], None] | None = None,
) -> T:
    """Call ``fn``; on a ``retry_on`` error wait ``base_delay * 2**n`` and try again.

    The last error is re-raised once ``attempts`` calls have been made. Errors in ``never_retry``
    pass straight through even when they are also instances of ``retry_on``.
    """
    for n in range(attempts):
        try:
            return fn()
        except never_retry:
            raise
        except retry_on as exc:
            if n == attempts - 1:
                raise
            if on_retry:
                on_retry(n + 1, exc)
            sleep(base_delay * 2**n)
    raise AssertionError("unreachable")  # pragma: no cover
