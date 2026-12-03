"""Ties the tool-call hooks together: loop detection plus the evidence journal."""

from __future__ import annotations

from typing import Any

from patchwork.escalation import Journal
from patchwork.loops import LoopDetector
from patchwork.tools import ToolResult, WriteRecord


class Guard:
    """Passed to a ``ToolSet`` as its observer; raises ``LoopDetected`` from inside a stage."""

    def __init__(self, detector: LoopDetector | None = None, journal: Journal | None = None):
        self.detector = detector or LoopDetector()
        self.journal = journal or Journal()

    def __call__(
        self, name: str, args: dict[str, Any], result: ToolResult, writes: list[WriteRecord]
    ) -> None:
        self.journal.record(name, args, result)
        for w in writes:
            self.detector.observe_write(w.path, w.before, w.after)
        self.detector.observe_call(
            name, args, test_output=result.text if name == "run_tests" else None
        )

    def observe_terminal(self, name: str, args: dict[str, Any], note: str) -> None:
        """A submit/escalate call that was rejected: count it so endless retries are caught."""
        self.journal.note(f"{name} rejected: {note[:120]}")
        self.detector.observe_call(name, args)

    def new_stage(self, stage: str) -> None:
        self.journal.stage = stage
        self.detector.reset_progress()
