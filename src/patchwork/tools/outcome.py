"""Classify a pytest run, shared by the reproduce stage and the reproduction check."""

from __future__ import annotations

from typing import Literal

from patchwork.sandbox import ExecResult, Sandbox

TestOutcome = Literal["passed", "failed", "error", "timeout", "no_tests", "not_run"]


def classify_pytest(res: ExecResult) -> TestOutcome:
    """Map a pytest exit code to an outcome.

    Exit 1 means tests ran and at least one failed. Collection or import errors exit 2, which
    is deliberately *not* ``failed``: a test that cannot even be imported shows nothing.
    """
    if res.timed_out:
        return "timeout"
    return {0: "passed", 1: "failed", 5: "no_tests"}.get(res.exit_code, "error")


def run_pytest(
    sandbox: Sandbox, targets: list[str], *, timeout: float = 120.0
) -> tuple[TestOutcome, ExecResult]:
    cmd = [*sandbox.pytest_command, "-q", "--no-header", "-p", "no:cacheprovider", "--", *targets]
    res = sandbox.exec(cmd, timeout=timeout)
    return classify_pytest(res), res
