"""The reproduction check: does an agent-written test really capture the bug?

A test is a valid reproduction iff it FAILS on ``base_commit`` and PASSES once the issue's real
fix is applied. The real fix (``Issue.fix_patch``) is ground truth that only this checker sees;
it never reaches the solver. See ADR 0007 for what the check does and does not prove.
"""

from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel

from patchwork.dataset.schema import Issue
from patchwork.sandbox import SandboxError, SandboxProvider
from patchwork.stages.reproduce import ReproductionResult, is_reproduction_path
from patchwork.tools import truncate
from patchwork.tools.outcome import TestOutcome, run_pytest


class ReproCheck(BaseModel):
    valid: bool
    reason: str  # "valid", or why not
    base_outcome: TestOutcome = "not_run"
    fixed_outcome: TestOutcome = "not_run"
    base_output: str = ""
    fixed_output: str = ""


def check_reproduction(
    repro: ReproductionResult,
    issue: Issue,
    snapshot: Path,
    sandboxes: SandboxProvider,
    *,
    test_timeout: float = 120.0,
) -> ReproCheck:
    """Run the agent's test on the base commit, then on the base commit plus the real fix."""
    if not repro.test_path or repro.test_path not in repro.files:
        return ReproCheck(valid=False, reason="no test was written")
    bad = [p for p in repro.files if not is_reproduction_path(p)]
    if bad:  # defence in depth: the tools already refuse these
        return ReproCheck(valid=False, reason=f"wrote files that are not tests: {bad}")
    if not issue.fix_patch.strip():
        return ReproCheck(valid=False, reason="the issue has no fix_patch to check against")

    with sandboxes.open(issue.repo, issue.base_commit, snapshot) as sb:
        for path, content in repro.files.items():
            sb.write_file(path, content)
        base_outcome, base = run_pytest(sb, [repro.test_path], timeout=test_timeout)
    base_output = truncate(base.output.strip(), 1500, keep_tail=0.7)
    if base_outcome != "failed":
        return ReproCheck(
            valid=False,
            reason=f"does not fail on the base commit (outcome: {base_outcome})",
            base_outcome=base_outcome,
            base_output=base_output,
        )

    with sandboxes.open(issue.repo, issue.base_commit, snapshot) as sb:
        try:
            sb.apply_patch(issue.fix_patch)
        except SandboxError as exc:
            return ReproCheck(
                valid=False,
                reason=f"fix_patch did not apply: {exc}",
                base_outcome=base_outcome,
                base_output=base_output,
            )
        for path, content in repro.files.items():
            sb.write_file(path, content)
        fixed_outcome, fixed = run_pytest(sb, [repro.test_path], timeout=test_timeout)
    fixed_output = truncate(fixed.output.strip(), 1500, keep_tail=0.7)
    valid = fixed_outcome == "passed"
    return ReproCheck(
        valid=valid,
        reason="valid" if valid else f"does not pass with the real fix (outcome: {fixed_outcome})",
        base_outcome=base_outcome,
        fixed_outcome=fixed_outcome,
        base_output=base_output,
        fixed_output=fixed_output,
    )
