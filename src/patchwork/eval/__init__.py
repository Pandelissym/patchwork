"""Evaluation harness."""

from patchwork.eval.baselines import BaselineSolver
from patchwork.eval.runner import run_eval
from patchwork.eval.solver import RunContext, Solver, Task, TriageResult

SOLVERS: dict[str, type] = {"baseline": BaselineSolver}

__all__ = ["SOLVERS", "BaselineSolver", "RunContext", "Solver", "Task", "TriageResult", "run_eval"]
