"""The evaluator: does a proposed patch resolve the issue? (ADR 0013)

Uses ground truth (``Issue.fix_patch`` and ``Issue.test_patch``) that the solver never sees. A
patch is *resolved* iff, on the base commit:

1. it applies;
2. every fail-to-pass test passes with it. Those are the tests in the files the maintainers'
   fix changed that fail on base plus the maintainers' tests and pass with the real fix;
3. no pass-to-pass test regresses: every other test that passes with the real fix still passes;
4. the agent's own reproduction test, if it wrote one, passes.

The same evaluation is run on the partial patch of an escalated run, to judge whether the
escalation was warranted (``Resolution.resolved`` then means "it had a resolving patch in hand").
"""

from __future__ import annotations

from pathlib import Path, PurePosixPath

from pydantic import BaseModel

from patchwork.dataset.schema import Issue
from patchwork.sandbox import SandboxError, SandboxProvider
from patchwork.tools import truncate
from patchwork.tools.outcome import run_pytest
from patchwork.tools.suite import SuiteRun, run_suite


class Resolution(BaseModel):
    evaluable: bool  # False when the ground truth could not be turned into a verdict
    resolved: bool
    reason: str  # "resolved", or the first criterion that failed
    applied: bool | None = None
    repro_passed: bool | None = None  # None: the agent wrote no reproduction test
    n_fail_to_pass: int = 0
    n_fail_to_pass_passed: int = 0
    n_pass_to_pass: int = 0
    regressions: list[str] = []
    output: str = ""
    suite_s: dict[str, float] = {}  # wall-clock seconds: base, gold, patched


def _module_of(path: str) -> str:
    return str(PurePosixPath(path).with_suffix("")).replace("/", ".")


def _in_files(test_id: str, modules: list[str]) -> bool:
    module = test_id.split("::", 1)[0]
    return any(module == m or module.startswith(m + ".") for m in modules)


def _unevaluable(reason: str, suite_s: dict[str, float] | None = None) -> Resolution:
    return Resolution(evaluable=False, resolved=False, reason=reason, suite_s=suite_s or {})


def reference_tests(
    issue: Issue,
    snapshot: Path,
    sandboxes: SandboxProvider,
    *,
    timeout: float,
    timings: dict[str, float] | None = None,
) -> tuple[set[str], set[str]] | str:
    """(fail-to-pass ids, pass-to-pass ids) from the real fix, or a string saying why not.

    ``timings``, if given, receives the wall-clock seconds of each suite run.
    """
    timings = timings if timings is not None else {}
    with sandboxes.open(issue.repo, issue.base_commit, snapshot) as sb:
        try:
            sb.apply_patch(issue.test_patch)
        except SandboxError as exc:
            return f"test_patch does not apply to the base commit: {exc}"
        # The whole suite, as for the fixed run: a targeted run of one file behaves differently
        # from the same file inside the full suite (click's pager tests, ADR 0014).
        before = run_suite(sb, timeout=timeout)
    timings["base"] = before.duration_s
    if not before.parsed:
        return f"the maintainers' tests on the base commit produced no results ({before.outcome})"
    with sandboxes.open(issue.repo, issue.base_commit, snapshot) as sb:
        try:
            sb.apply_patch(issue.fix_patch)
            sb.apply_patch(issue.test_patch)
        except SandboxError as exc:
            return f"the real fix does not apply to the base commit: {exc}"
        gold = run_suite(sb, timeout=timeout)
    timings["gold"] = gold.duration_s
    if not gold.parsed:
        return f"the suite with the real fix produced no results (outcome: {gold.outcome})"
    modules = [_module_of(p) for p in issue.test_files_changed]
    f2p = {
        t for t in gold.passed_ids if _in_files(t, modules) and before.results.get(t) != "passed"
    }
    return f2p, gold.passed_ids - f2p


def evaluate_patch(
    diff: str,
    issue: Issue,
    snapshot: Path,
    sandboxes: SandboxProvider,
    *,
    test_files: dict[str, str] | None = None,
    test_path: str | None = None,
    suite_timeout: float = 600.0,
) -> Resolution:
    """Judge ``diff`` against the issue's ground truth. Never raises for a bad patch."""
    if not issue.test_patch.strip() or not issue.fix_patch.strip():
        return _unevaluable("the issue has no fix_patch or test_patch")
    timings: dict[str, float] = {}
    ref = reference_tests(issue, snapshot, sandboxes, timeout=suite_timeout, timings=timings)
    if isinstance(ref, str):
        return _unevaluable(ref, timings)
    f2p, p2p = ref
    if not f2p:
        return _unevaluable("no fail-to-pass tests could be identified from the real fix", timings)
    if not diff.strip():
        return Resolution(
            evaluable=True,
            resolved=False,
            reason="no patch",
            applied=False,
            n_fail_to_pass=len(f2p),
            n_pass_to_pass=len(p2p),
            suite_s=timings,
        )

    with sandboxes.open(issue.repo, issue.base_commit, snapshot) as sb:
        try:
            sb.apply_patch(diff)
        except SandboxError as exc:
            return Resolution(
                evaluable=True,
                resolved=False,
                reason="the patch does not apply",
                applied=False,
                n_fail_to_pass=len(f2p),
                n_pass_to_pass=len(p2p),
                output=truncate(str(exc), 1500),
            )
        try:
            sb.apply_patch(issue.test_patch)
        except SandboxError as exc:  # the diff touched files the maintainers' tests also change
            return Resolution(
                evaluable=True,
                resolved=False,
                reason="the patch conflicts with the maintainers' test changes",
                applied=False,
                n_fail_to_pass=len(f2p),
                n_pass_to_pass=len(p2p),
                output=truncate(str(exc), 1500),
            )
        run: SuiteRun = run_suite(sb, timeout=suite_timeout)
        timings["patched"] = run.duration_s
        repro_passed: bool | None = None
        if test_path and test_files and test_path in test_files:
            for path, content in test_files.items():
                sb.write_file(path, content)
            outcome, _ = run_pytest(sb, [test_path], timeout=suite_timeout)
            repro_passed = outcome == "passed"
    f2p_passed = len(f2p & run.passed_ids)
    broken = sorted(p2p - run.passed_ids) if run.parsed else sorted(p2p)
    resolved = f2p_passed == len(f2p) and not broken and repro_passed is not False
    if resolved:
        reason = "resolved"
    elif f2p_passed < len(f2p):
        reason = f"{len(f2p) - f2p_passed} of {len(f2p)} fail-to-pass tests still fail"
    elif broken:
        reason = f"{len(broken)} previously passing tests now fail"
    else:
        reason = "the agent's own reproduction test does not pass"
    return Resolution(
        evaluable=True,
        resolved=resolved,
        reason=reason,
        applied=True,
        repro_passed=repro_passed,
        n_fail_to_pass=len(f2p),
        n_fail_to_pass_passed=f2p_passed,
        n_pass_to_pass=len(p2p),
        regressions=broken[:50],
        output=truncate(run.output.strip(), 1500, keep_tail=0.7) if not resolved else "",
        suite_s=timings,
    )
