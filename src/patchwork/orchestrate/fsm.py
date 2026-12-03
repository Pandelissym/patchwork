"""Orchestrator A: a fixed state machine, reproduce -> fix -> verify -> report (ADR 0012).

Code, not the model, decides the order of the stages and when to give up. The model only works
inside a stage. In ``fix_directly`` mode the reproduce state is skipped.
"""

from __future__ import annotations

from patchwork.budget import Budget
from patchwork.escalation import Outcome, ReasonCode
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
from patchwork.stages.reproduce import ReproductionResult, reproduce
from patchwork.tools import truncate
from patchwork.tools.suite import run_suite
from patchwork.trace import TraceWriter

NAME = "fsm"


def solve_fsm(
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
    repro: ReproductionResult | None = None
    partial = ""

    def escalate(reason: ReasonCode, detail: str = "") -> Outcome:
        esc = make_escalation(reason, detail, budget=budget, guard=guard, partial_patch=partial)
        return escalation_outcome(esc, trace, orchestrator=NAME, mode=cfg.mode, reproduction=repro)

    try:
        if cfg.mode == "reproduce_first":
            repro, early = _reproduce_state(task, sandbox, llm, trace, budget, cfg, guard)
            if early is not None:
                return early
        baseline = run_suite(sandbox, timeout=cfg.suite_timeout)
        with span(trace, "fix"):
            result = fix(
                task,
                sandbox,
                llm,
                trace,
                budget,
                guard,
                model=cfg.model,
                cfg=cfg.fix_config(),
                repro=repro,
                baseline=baseline,
            )
        partial = result.patch
        if result.status != "patched":
            esc = fix_escalation(result, budget, guard, test_expected=False)
            return escalation_outcome(
                esc, trace, orchestrator=NAME, mode=cfg.mode, reproduction=repro
            )
        guard.new_stage("verify")
        with span(trace, "verify"):
            verdict = independent_verify(result, fresh, baseline, cfg)
        trace.emit(
            "verify", "result", result=verdict.model_dump(exclude={"output"}) | {"ok": verdict.ok}
        )
        if not verdict.ok:
            guard.journal.last_test_output = verdict.output or verdict.message
            return escalate(
                "breaks_existing_tests" if verdict.rejection == "regression" else "fix_failed",
                f"The final diff failed independent verification: "
                f"{truncate(verdict.message, 300).splitlines()[0]}",
            )
        with span(trace, "report"):
            return patch_outcome(
                result, trace, orchestrator=NAME, mode=cfg.mode, reproduction=repro
            )
    except StageFailure as exc:
        partial = exc.partial_patch or partial
        return escalate("stage_error", str(exc))
    except Exception as exc:  # the run must end in a patch or an escalation, never a crash
        return escalate("stage_error", f"{type(exc).__name__}: {exc}")


def _reproduce_state(
    task: Task,
    sandbox: Sandbox,
    llm: LLMClient,
    trace: TraceWriter,
    budget: Budget,
    cfg: OrchestratorConfig,
    guard: Guard,
) -> tuple[ReproductionResult | None, Outcome | None]:
    """Up to ``max_repro_attempts`` tries: (reproduction, None), or (last try, an escalation)."""
    hint = ""
    last: ReproductionResult | None = None
    for attempt in range(1, cfg.max_repro_attempts + 1):
        with span(trace, "reproduce"):
            last = reproduce(
                task,
                sandbox,
                llm,
                trace,
                model=cfg.reproduce_with,
                max_steps=cfg.repro_steps_per_attempt,
                test_timeout=cfg.test_timeout,
                budget=budget,
                guard=guard,
                hint=hint,
                allow_escalate=True,
            )
        trace.emit("reproduce", "result", result=last.model_dump(exclude={"files"}))
        if last.status == "submitted":
            return last, None
        reason, detail = None, ""
        if last.status == "declared_ambiguous":
            reason, detail = "ambiguous_issue", last.summary
        elif last.status == "loop_detected":
            reason = "loop_detected"
        elif (over := budget.exceeded()) is not None:
            reason, detail = "budget_exhausted", str(over)
        if reason is not None:
            esc = make_escalation(reason, detail, budget=budget, guard=guard)
            return last, escalation_outcome(
                esc, trace, orchestrator=NAME, mode=cfg.mode, reproduction=last
            )
        guard.journal.note(f"reproduction attempt {attempt} ended: {last.status}")
        hint += f"- Attempt {attempt} ended without a failing test ({last.status}). "
        for path in last.files:  # leftovers of a failed attempt must not pollute later runs
            sandbox.exec(["rm", "-f", "--", path], timeout=30)
            guard.detector.forget(path)
        if last.pre_fix_output:
            hint += f"Its last output: {truncate(last.pre_fix_output, 400)}\n"
    esc = make_escalation(
        "no_valid_reproduction",
        f"{cfg.max_repro_attempts} attempts did not produce a test that fails on the bug.",
        budget=budget,
        guard=guard,
    )
    return last, escalation_outcome(esc, trace, orchestrator=NAME, mode=cfg.mode, reproduction=last)
