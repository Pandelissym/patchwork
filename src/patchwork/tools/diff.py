"""Unified diffs between what a sandbox started with and what the agent left there."""

from __future__ import annotations

import difflib


def _lines(text: str) -> list[str]:
    out = text.splitlines(keepends=True)
    if out and not out[-1].endswith("\n"):
        out[-1] += "\n\\ No newline at end of file\n"
    return out


def unified_diff(path: str, before: str | None, after: str | None) -> str:
    """A ``git apply``-able diff for one file. ``None`` means the file does not exist."""
    if before == after:
        return ""
    a = f"a/{path}" if before is not None else "/dev/null"
    b = f"b/{path}" if after is not None else "/dev/null"
    body = list(
        difflib.unified_diff(_lines(before or ""), _lines(after or ""), a, b, n=3, lineterm="\n")
    )
    if not body:
        return ""
    header = f"diff --git a/{path} b/{path}\n"
    if before is None:
        header += "new file mode 100644\n"
    return header + "".join(body)


def diff_files(originals: dict[str, str | None], current: dict[str, str]) -> str:
    """Diff of every path in ``current`` against its original content, sorted by path."""
    return "".join(unified_diff(p, originals.get(p), current[p]) for p in sorted(current))
