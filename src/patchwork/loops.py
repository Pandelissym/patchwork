"""Loop detection for agent tool calls (ADR 0010).

Three signals, each raising ``LoopDetected``:

* **repeat**: the same tool call (name and arguments) made ``max_repeat`` times with no change
  to the files in between. Re-running tests after an edit is fine; doing it twice without
  editing is not.
* **undo**: edits that restore a file to a content it already had, ``max_undos`` times.
* **no progress**: ``no_progress_steps`` consecutive tool calls that neither changed a file nor
  changed the test result. Reading around without ever acting ends here.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Literal

LoopKind = Literal["repeat", "undo", "no_progress"]


class LoopDetected(Exception):
    def __init__(self, kind: LoopKind, detail: str) -> None:
        self.kind = kind
        self.detail = detail
        super().__init__(f"loop detected ({kind}): {detail}")


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()[:16]


def call_key(name: str, args: dict[str, Any]) -> str:
    return name + ":" + json.dumps(args, sort_keys=True, default=str)


_NOISE = re.compile(r"\d+(\.\d+)?s\b|\bin \d+(\.\d+)?|0x[0-9a-f]+|/tmp/\S+")


def output_signature(text: str) -> str:
    """Fingerprint of a test run that ignores timings, addresses and temp paths."""
    return _digest(_NOISE.sub("", text))


class LoopDetector:
    def __init__(self, *, max_repeat: int = 3, max_undos: int = 2, no_progress_steps: int = 20):
        self.max_repeat = max_repeat
        self.max_undos = max_undos
        self.no_progress_steps = no_progress_steps
        self._since_change: dict[str, int] = {}  # call key -> times made since the last change
        self._seen: dict[str, set[str]] = {}  # path -> content hashes it has had
        self._current: dict[str, str] = {}  # path -> hash of its content now
        self._undos = 0
        self._idle = 0
        self._last_test_sig: str | None = None

    def reset_progress(self) -> None:
        """Call at a stage boundary: the next stage gets a fresh patience window."""
        self._idle = 0
        self._since_change.clear()

    def forget(self, path: str) -> None:
        """A file was deleted outside the tools; writing it again is not an undo."""
        self._seen.pop(path, None)
        self._current.pop(path, None)

    def observe_call(
        self, name: str, args: dict[str, Any], *, test_output: str | None = None
    ) -> None:
        """Record one tool call (made or rejected). ``test_output`` is set for test runs."""
        key = call_key(name, args)
        self._since_change[key] = self._since_change.get(key, 0) + 1
        progressed = False
        if test_output is not None:
            sig = output_signature(test_output)
            progressed = sig != self._last_test_sig
            self._last_test_sig = sig
        self._idle = 0 if progressed else self._idle + 1
        if self._since_change[key] >= self.max_repeat:
            raise LoopDetected(
                "repeat", f"{name} called {self._since_change[key]} times with the same arguments"
            )
        if self._idle >= self.no_progress_steps:
            raise LoopDetected(
                "no_progress",
                f"{self._idle} tool calls in a row changed neither the code nor the test result",
            )

    def observe_write(self, path: str, before: str | None, after: str) -> None:
        """Record a file write. ``before`` is the previous content, ``None`` for a new file."""
        seen = self._seen.setdefault(path, set())
        if before is not None and self._current.get(path) is None:
            h = _digest(before)
            seen.add(h)
            self._current[path] = h
        new = _digest(after)
        if new == self._current.get(path):
            return  # a no-op write is neither progress nor an undo
        reverted = new in seen
        seen.add(new)
        self._current[path] = new
        self._since_change.clear()
        self._idle = 0
        if reverted:
            self._undos += 1
            if self._undos >= self.max_undos:
                raise LoopDetected("undo", f"edits to {path} keep restoring an earlier version")
