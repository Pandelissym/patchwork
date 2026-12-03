"""The LLM-backed solver. Phase 3 gives it a reproduce stage; fixing arrives in phase 4."""

from __future__ import annotations

from pathlib import Path

from patchwork.eval.baselines import BaselineSolver
from patchwork.eval.solver import RunContext, Task
from patchwork.llm import LLMClient, Usage
from patchwork.sandbox import Sandbox
from patchwork.stages.reproduce import ReproductionResult, reproduce

DEFAULT_MODEL = "claude-sonnet-4-5"


class AgentSolver:
    """Reproduces issues with a tool-calling agent.

    Localization is part of the agent's own loop (ADR 0005), so until the fix stage exists the
    file ranking is the free BM25 baseline, which keeps rows comparable across solvers.
    """

    name = "agent"

    def __init__(
        self,
        llm: LLMClient,
        *,
        model: str = DEFAULT_MODEL,
        max_steps: int = 20,
        max_cost_usd: float | None = 0.5,
        test_timeout: float = 120.0,
    ) -> None:
        self.llm = llm
        self.model = model
        self.max_steps = max_steps
        self.max_cost_usd = max_cost_usd
        self.test_timeout = test_timeout
        self._baseline = BaselineSolver()

    def localize(self, task: Task, repo_path: Path, ctx: RunContext) -> list[str]:
        return self._baseline.localize(task, repo_path, ctx)

    def reproduce(
        self, task: Task, sandbox: Sandbox, ctx: RunContext, usage: Usage
    ) -> ReproductionResult:
        return reproduce(
            task,
            sandbox,
            self.llm,
            ctx.trace,
            model=self.model,
            max_steps=self.max_steps,
            max_cost_usd=self.max_cost_usd,
            test_timeout=self.test_timeout,
            usage=usage,
        )
