"""Evaluation harness."""

from patchwork.eval.agent import AgentSolver, FsmSolver, LoopSolver
from patchwork.eval.baselines import BaselineSolver
from patchwork.eval.oracle import NoopSolver, OracleSolver
from patchwork.eval.repro_check import ReproCheck, check_reproduction
from patchwork.eval.resolution import Resolution, evaluate_patch
from patchwork.eval.runner import run_eval
from patchwork.eval.solver import Reproducer, Resolver, RunContext, Solver, Task

SOLVERS: dict[str, type] = {
    "baseline": BaselineSolver,
    "agent": AgentSolver,
    "agent-fsm": FsmSolver,
    "agent-loop": LoopSolver,
}

__all__ = [
    "SOLVERS",
    "AgentSolver",
    "BaselineSolver",
    "FsmSolver",
    "LoopSolver",
    "NoopSolver",
    "OracleSolver",
    "ReproCheck",
    "Reproducer",
    "Resolution",
    "Resolver",
    "RunContext",
    "Solver",
    "Task",
    "check_reproduction",
    "evaluate_patch",
    "run_eval",
]
