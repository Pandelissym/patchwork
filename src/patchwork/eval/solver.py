"""The contract between the eval harness and any agent configuration."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Protocol, runtime_checkable

from pydantic import BaseModel

from patchwork.dataset.schema import Issue
from patchwork.trace import TraceWriter

if TYPE_CHECKING:
    from patchwork.budget import Budget
    from patchwork.escalation import Outcome
    from patchwork.llm import Usage
    from patchwork.orchestrate import SandboxFactory
    from patchwork.sandbox import Sandbox
    from patchwork.stages.reproduce import ReproductionResult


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


@dataclass
class RunContext:
    trace: TraceWriter
    stage: str = ""


class Solver(Protocol):
    name: str

    def localize(self, task: Task, repo_path: Path, ctx: RunContext) -> list[str]:
        """Return repo-relative source paths, most likely culprit first."""
        ...


@runtime_checkable
class Reproducer(Protocol):
    """Optional capability: write a failing test for the task inside a sandbox."""

    def reproduce(
        self, task: Task, sandbox: Sandbox, ctx: RunContext, usage: Usage
    ) -> ReproductionResult:
        """Accumulate model tokens and cost into ``usage`` as the stage runs."""
        ...


@runtime_checkable
class Resolver(Protocol):
    """Optional capability: take an issue all the way to a patch or an escalation.

    ``solve`` must return an ``Outcome`` rather than raise; the runner still guards against a
    solver that does, and records that as a ``stage_error`` escalation.
    """

    def make_budget(self) -> Budget: ...

    def solve(
        self,
        task: Task,
        sandbox: Sandbox,
        fresh: SandboxFactory,
        ctx: RunContext,
        budget: Budget,
    ) -> Outcome:
        """Work in ``sandbox``; ``fresh()`` opens another sandbox on the same snapshot."""
        ...
