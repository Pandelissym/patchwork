"""Pieces both orchestrators share: configuration, outcomes, stage spans, final verification."""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass
from typing import Any

from patchwork.budget import Budget
from patchwork.escalation import REASON_TEXT, Escalation, Outcome, Patch, ReasonCode
from patchwork.guard import Guard
from patchwork.sandbox import Sandbox, SandboxError
from patchwork.stages.fix import FixConfig, FixResult, Mode, Verification, run_checks
from patchwork.stages.reproduce import ReproductionResult
from patchwork.tools.suite import SuiteRun
from patchwork.trace import TraceWriter

SandboxFactory = Callable[[], AbstractContextManager[Sandbox]]


@dataclass
class OrchestratorConfig:
    model: str
    reproduce_model: str | None = None  # route the reproduce stage elsewhere (ADR 0015)
    mode: Mode = "reproduce_first"
    max_repro_attempts: int = 3
    repro_steps_per_attempt: int = 10
    test_timeout: float = 120.0
    suite_timeout: float = 600.0
    max_submissions: int = 3

    @property
    def reproduce_with(self) -> str:
        return self.reproduce_model or self.model

    def fix_config(self, **overrides: Any) -> FixConfig:
        return FixConfig(
            mode=self.mode,
            max_submissions=self.max_submissions,
            test_timeout=self.test_timeout,
            suite_timeout=self.suite_timeout,
            **overrides,
        )


@contextmanager
def span(trace: TraceWriter, stage: str) -> Iterator[None]:
    """Bracket a stage with ``stage_start``/``stage_end``; an exception becomes an ``error``."""
    trace.emit(stage, "stage_start")
    start = time.perf_counter()
    try:
        yield
    except Exception as exc:
        trace.emit(
            stage,
            "error",
            result=f"{type(exc).__name__}: {exc}",
            duration_ms=(time.perf_counter() - start) * 1000,
        )
        raise
    trace.emit(stage, "stage_end", duration_ms=(time.perf_counter() - start) * 1000)


def make_escalation(
    reason: ReasonCode,
    detail: str,
    *,
    budget: Budget,
    guard: Guard,
    partial_patch: str = "",
) -> Escalation:
    summary = REASON_TEXT[reason] + (f" {detail.strip()}" if detail.strip() else "")
    return Escalation(
        reason=reason,
        summary=summary,
        evidence=guard.journal.evidence(partial_patch=partial_patch, cost=budget.snapshot()),
    )


def escalation_outcome(
    escalation: Escalation,
    trace: TraceWriter,
    *,
    orchestrator: str,
    mode: str,
    reproduction: ReproductionResult | None = None,
) -> Outcome:
    trace.emit("escalate", "escalation", result=escalation.model_dump())
    return Outcome(
        kind="escalation",
        escalation=escalation,
        reproduction=reproduction,
        orchestrator=orchestrator,
        mode=mode,
    )


def patch_outcome(
    fix: FixResult,
    trace: TraceWriter,
    *,
    orchestrator: str,
    mode: str,
    reproduction: ReproductionResult | None,
) -> Outcome:
    unchecked = fix.verification is not None and not fix.verification.baseline_usable
    note = " [warning: regressions were not checked; the baseline suite was unreadable]"
    patch = Patch(
        diff=fix.patch,
        summary=fix.summary + (note if unchecked else ""),
        test_path=fix.test_path,
        test_files=fix.test_files,
    )
    trace.emit("report", "result", result={"kind": "patch", "summary": fix.summary})
    return Outcome(
        kind="patch", patch=patch, reproduction=reproduction, orchestrator=orchestrator, mode=mode
    )


def fix_escalation(
    fix: FixResult, budget: Budget, guard: Guard, *, test_expected: bool
) -> Escalation:
    """Turn a fix stage that did not produce a verified patch into an escalation."""
    v = fix.verification
    detail = fix.summary
    reason: ReasonCode
    match fix.status:
        case "declared_ambiguous":
            reason = "ambiguous_issue"
        case "budget_exhausted":
            reason, detail = "budget_exhausted", _budget_detail(budget)
        case "loop_detected":
            reason = "loop_detected"
        case "breaks_existing_tests":
            reason = "breaks_existing_tests"
            detail = f"Regressions: {', '.join(v.regressions[:10])}." if v else ""
        case _:
            reason = "fix_failed"
            if test_expected and v and v.rejection in ("test_not_failing", "no_test"):
                reason = "no_valid_reproduction"
                detail = "The test it wrote never demonstrated the bug."
            elif v and not detail:
                detail = f"Last verification: {v.message.splitlines()[0]}"
    return make_escalation(reason, detail, budget=budget, guard=guard, partial_patch=fix.patch)


def _budget_detail(budget: Budget) -> str:
    over = budget.exceeded()
    return str(over) if over else ""


def independent_verify(
    fix: FixResult,
    fresh: SandboxFactory,
    baseline: SuiteRun,
    cfg: OrchestratorConfig,
) -> Verification:
    """Apply the finished diff to a brand-new sandbox and run the checks there.

    The fix stage verified the edits in place; this confirms the *diff* stands on its own.
    """
    with fresh() as sandbox:
        for path, content in fix.test_files.items():
            sandbox.write_file(path, content)
        try:
            sandbox.apply_patch(fix.patch)
        except SandboxError as exc:
            return Verification(
                ok=False, rejection="invalid", message=f"The final diff does not apply: {exc}"
            )
        return run_checks(sandbox, cfg.fix_config(), test_path=fix.test_path, baseline=baseline)
