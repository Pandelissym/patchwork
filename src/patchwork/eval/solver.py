"""The contract between the eval harness and any agent configuration."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from pydantic import BaseModel

from patchwork.dataset.schema import Category, Issue
from patchwork.trace import TraceWriter


class Task(BaseModel):
    """What an agent is allowed to see: the issue text, never the ground truth."""

    id: str
    repo: str
    number: int
    title: str
    body: str

    @classmethod
    def from_issue(cls, issue: Issue) -> Task:
        return cls(
            id=issue.id, repo=issue.repo, number=issue.number, title=issue.title, body=issue.body
        )


class TriageResult(BaseModel):
    category: Category
    labels: list[str] = []
    duplicate_of: int | None = None
    rationale: str | None = None


@dataclass
class RunContext:
    trace: TraceWriter
    stage: str = ""


class Solver(Protocol):
    name: str

    def triage(self, task: Task, ctx: RunContext) -> TriageResult: ...

    def localize(self, task: Task, repo_path: Path, ctx: RunContext) -> list[str]:
        """Return repo-relative source paths, most likely culprit first."""
        ...
