"""LLM-backed solvers: ``agent`` (reproduce only), ``agent-fsm`` and ``agent-loop``."""

from __future__ import annotations

from pathlib import Path

from patchwork.budget import Budget
from patchwork.escalation import Outcome
from patchwork.eval.baselines import BaselineSolver
from patchwork.eval.solver import RunContext, Task
from patchwork.llm import LLMClient, Usage
from patchwork.orchestrate import OrchestratorConfig, SandboxFactory, solve_fsm, solve_loop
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


class _OrchestratedSolver:
    """Shared setup for the two end-to-end solvers; subclasses pick the orchestrator."""

    name = ""
    _orchestrate = staticmethod(solve_fsm)

    def __init__(
        self,
        llm: LLMClient,
        *,
        model: str = DEFAULT_MODEL,
        reproduce_model: str | None = None,
        mode: str = "reproduce_first",
        max_steps: int | None = 40,
        max_cost_usd: float | None = 2.0,
        max_tokens: int | None = 2_000_000,
        max_seconds: float | None = 900.0,
        max_repro_attempts: int = 3,
        test_timeout: float = 120.0,
        suite_timeout: float = 600.0,
    ) -> None:
        if mode not in ("reproduce_first", "fix_directly"):
            raise ValueError(f"unknown mode {mode!r}; use reproduce_first or fix_directly")
        self.llm = llm
        self.limits = {
            "max_steps": max_steps,
            "max_cost_usd": max_cost_usd,
            "max_tokens": max_tokens,
            "max_seconds": max_seconds,
        }
        self.cfg = OrchestratorConfig(
            model=model,
            reproduce_model=reproduce_model,
            mode=mode,  # type: ignore[arg-type]
            max_repro_attempts=max_repro_attempts,
            test_timeout=test_timeout,
            suite_timeout=suite_timeout,
        )
        self._baseline = BaselineSolver()

    def localize(self, task: Task, repo_path: Path, ctx: RunContext) -> list[str]:
        return self._baseline.localize(task, repo_path, ctx)

    def make_budget(self) -> Budget:
        return Budget(**self.limits)

    def solve(
        self, task: Task, sandbox: Sandbox, fresh: SandboxFactory, ctx: RunContext, budget: Budget
    ) -> Outcome:
        return self._orchestrate(task, sandbox, fresh, self.llm, ctx.trace, budget, self.cfg)


class FsmSolver(_OrchestratedSolver):
    """Fixed state machine: reproduce -> fix -> verify -> report."""

    name = "agent-fsm"
    _orchestrate = staticmethod(solve_fsm)


class LoopSolver(_OrchestratedSolver):
    """One free-form tool-calling agent loop with submit_patch and escalate tools."""

    name = "agent-loop"
    _orchestrate = staticmethod(solve_loop)
