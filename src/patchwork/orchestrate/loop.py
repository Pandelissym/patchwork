"""Orchestrator B: one free-form tool-calling agent loop (ADR 0012).

The model gets the same tools as the state machine plus ``submit_patch`` and ``escalate`` and
decides for itself when to explore, write a test, edit or give up. Budgets, loop detection,
verification of the submission and the trace format are identical to the state machine's.
"""

from __future__ import annotations

from patchwork.budget import Budget
from patchwork.escalation import Outcome
from patchwork.eval.solver import Task
from patchwork.guard import Guard
from patchwork.llm import LLMClient
from patchwork.orchestrate.common import (
    OrchestratorConfig,
    SandboxFactory,
    escalation_outcome,
    fix_escalation,
    independent_verify,
    make_escalation,
    patch_outcome,
    span,
)
from patchwork.sandbox import Sandbox
from patchwork.stages.fix import StageFailure, fix
from patchwork.stages.reproduce import ReproductionResult
from patchwork.tools import truncate
from patchwork.tools.suite import run_suite
from patchwork.trace import TraceWriter

NAME = "loop"


def _reproduction_of(
    test_path: str | None, files: dict[str, str], *, proven: bool
) -> ReproductionResult | None:
    """Describe the test the loop agent chose, in the shape the reproduction check expects."""
    if not test_path or test_path not in files:
        return None
    return ReproductionResult(
        status="submitted",
        test_path=test_path,
        files=files,
        pre_fix_outcome="failed" if proven else "not_run",  # proven by reverting the edits
        summary="written and named by the free-form loop",
    )


def solve_loop(
    task: Task,
    sandbox: Sandbox,
    fresh: SandboxFactory,
    llm: LLMClient,
    trace: TraceWriter,
    budget: Budget,
    cfg: OrchestratorConfig,
    guard: Guard | None = None,
) -> Outcome:
    """Always returns an outcome. Any exception becomes a ``stage_error`` escalation."""
    guard = guard or Guard()
    partial = ""
    reproduction: ReproductionResult | None = None
    reproduce_first = cfg.mode == "reproduce_first"
    try:
        baseline = run_suite(sandbox, timeout=cfg.suite_timeout)
        fix_cfg = cfg.fix_config(
            may_write_tests=True, test_required=reproduce_first, prove_test_fails=reproduce_first
        )
        with span(trace, "agent"):
            result = fix(
                task,
                sandbox,
                llm,
                trace,
                budget,
                guard,
                model=cfg.model,
                cfg=fix_cfg,
                baseline=baseline,
            )
        partial = result.patch
        reproduction = _reproduction_of(result.test_path, result.test_files, proven=reproduce_first)
        if result.status != "patched":
            esc = fix_escalation(result, budget, guard, test_expected=reproduce_first)
            return escalation_outcome(
                esc, trace, orchestrator=NAME, mode=cfg.mode, reproduction=reproduction
            )
        guard.new_stage("verify")
        with span(trace, "verify"):
            verdict = independent_verify(result, fresh, baseline, cfg)
        trace.emit("verify", "result", result={"ok": verdict.ok, "message": verdict.message[:500]})
        if not verdict.ok:
            guard.journal.last_test_output = verdict.output or verdict.message
            reason = "breaks_existing_tests" if verdict.rejection == "regression" else "fix_failed"
            esc = make_escalation(
                reason,
                f"The final diff failed independent verification: "
                f"{truncate(verdict.message, 300).splitlines()[0]}",
                budget=budget,
                guard=guard,
                partial_patch=partial,
            )
            return escalation_outcome(
                esc, trace, orchestrator=NAME, mode=cfg.mode, reproduction=reproduction
            )
        with span(trace, "report"):
            return patch_outcome(
                result, trace, orchestrator=NAME, mode=cfg.mode, reproduction=reproduction
            )
    except Exception as exc:  # the run must end in a patch or an escalation, never a crash
        if isinstance(exc, StageFailure):
            partial = exc.partial_patch or partial
        detail = str(exc) if isinstance(exc, StageFailure) else f"{type(exc).__name__}: {exc}"
        esc = make_escalation(
            "stage_error", detail, budget=budget, guard=guard, partial_patch=partial
        )
        return escalation_outcome(
            esc, trace, orchestrator=NAME, mode=cfg.mode, reproduction=reproduction
        )
