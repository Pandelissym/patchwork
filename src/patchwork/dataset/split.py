"""Deterministic dev/test split, stable when issues are added or removed."""

from __future__ import annotations

import hashlib

from patchwork.dataset.schema import Split

TEST_FRACTION = 0.3


def assign_split(issue_id: str, test_fraction: float = TEST_FRACTION) -> Split:
    bucket = int(hashlib.sha256(issue_id.encode()).hexdigest()[:8], 16) % 10_000
    return "test" if bucket < test_fraction * 10_000 else "dev"
