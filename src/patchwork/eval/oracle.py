"""Evaluator-side control solvers: ``oracle`` and ``noop``. Never agents (ADR 0014).

``oracle`` submits the issue's real ``fix_patch``, so it reads ground truth that agents must
never see. It exists only to validate the evaluator: an evaluator that does not resolve the
real fix is broken. ``noop`` submits a patch that applies but changes nothing (an appended
comment), or an empty patch: an evaluator that resolves it is broken in the other direction.

Both are built from the ``Issue`` list on the evaluator side and look patches up by task id.
They are not LLM-backed, cost nothing, and are refused on the held-out split by the CLI unless
``--milestone`` is given, like every other solver.
"""

from __future__ import annotations

import difflib
from collections.abc import Iterable
from pathlib import Path

from patchwork.budget import Budget
from patchwork.dataset.schema import Issue
from patchwork.escalation import Outcome, Patch
from patchwork.eval.baselines import BaselineSolver
from patchwork.eval.solver import RunContext, Task
from patchwork.orchestrate import SandboxFactory
from patchwork.sandbox import Sandbox


class _ControlSolver:
    name = ""

    def __init__(self, issues: Iterable[Issue]) -> None:
        self._issues = {i.id: i for i in issues}
        self._baseline = BaselineSolver()

    def localize(self, task: Task, repo_path: Path, ctx: RunContext) -> list[str]:
        return self._baseline.localize(task, repo_path, ctx)

    def make_budget(self) -> Budget:
        return Budget(max_steps=None, max_cost_usd=None, max_tokens=None, max_seconds=None)

    def _patch(self, issue: Issue, sandbox: Sandbox) -> str:
        raise NotImplementedError

    def solve(
        self, task: Task, sandbox: Sandbox, fresh: SandboxFactory, ctx: RunContext, budget: Budget
    ) -> Outcome:
        diff = self._patch(self._issues[task.id], sandbox)
        ctx.trace.emit("solve", "result", result={"control": self.name, "diff_chars": len(diff)})
        return Outcome(
            kind="patch",
            patch=Patch(diff=diff, summary=f"{self.name} control"),
            orchestrator=self.name,
        )


class OracleSolver(_ControlSolver):
    """Submits the maintainers' real source fix. Ground truth: evaluator validation only."""

    name = "oracle"

    def _patch(self, issue: Issue, sandbox: Sandbox) -> str:
        return issue.fix_patch


class NoopSolver(_ControlSolver):
    """Submits a patch that must not resolve anything: a comment line, or nothing at all."""

    name = "noop"

    def __init__(self, issues: Iterable[Issue], *, empty: bool = False) -> None:
        super().__init__(issues)
        self.empty = empty

    def _patch(self, issue: Issue, sandbox: Sandbox) -> str:
        if self.empty or not issue.src_files_changed:
            return ""
        path = issue.src_files_changed[0]
        old = sandbox.read_file(path).splitlines(keepends=True)
        if old and not old[-1].endswith("\n"):
            old[-1] += "\n"
        new = [*old, "# patchwork noop control\n"]
        return "".join(difflib.unified_diff(old, new, f"a/{path}", f"b/{path}"))
