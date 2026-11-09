"""Append-only JSONL trace writer and reader."""

from __future__ import annotations

from pathlib import Path
from types import TracebackType
from typing import Any, Self

from patchwork.trace.events import EventKind, TraceEvent


class TraceWriter:
    """Writes the events of one issue's run to ``<run_dir>/traces/<issue_id>.jsonl``."""

    def __init__(self, run_dir: Path, run_id: str, issue_id: str) -> None:
        self.run_id = run_id
        self.issue_id = issue_id
        self.path = run_dir / "traces" / f"{issue_id}.jsonl"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._fh = self.path.open("a", encoding="utf-8")
        self._step = 0

    def emit(self, stage: str, kind: EventKind, **fields: Any) -> TraceEvent:
        event = TraceEvent(
            run_id=self.run_id,
            issue_id=self.issue_id,
            stage=stage,
            step=self._step,
            kind=kind,
            **fields,
        )
        self._step += 1
        self._fh.write(event.model_dump_json(exclude_none=True) + "\n")
        self._fh.flush()
        return event

    def close(self) -> None:
        self._fh.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()


def read_trace(path: Path) -> list[TraceEvent]:
    with path.open(encoding="utf-8") as fh:
        return [TraceEvent.model_validate_json(line) for line in fh if line.strip()]
