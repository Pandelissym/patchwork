"""Evaluation harness."""

from patchwork.eval.agent import AgentSolver
from patchwork.eval.baselines import BaselineSolver
from patchwork.eval.repro_check import ReproCheck, check_reproduction
from patchwork.eval.runner import run_eval
from patchwork.eval.solver import Reproducer, RunContext, Solver, Task

SOLVERS: dict[str, type] = {"baseline": BaselineSolver, "agent": AgentSolver}

__all__ = [
    "SOLVERS",
    "AgentSolver",
    "BaselineSolver",
    "ReproCheck",
    "Reproducer",
    "RunContext",
    "Solver",
    "Task",
    "check_reproduction",
    "run_eval",
]
