"""Fix stage: a tool-calling loop that edits source until the fix is verified (ADR 0010, 0011).

The model reads and searches the repo, edits source files and runs tests. It ends the stage by
calling ``submit_patch`` or ``escalate``. A submission is never trusted: the stage re-runs the
agent's reproduction test and the whole suite itself, and only accepts a diff when the test
passes and no test that passed before the edits fails now. A rejected submission is returned to
the model as a readable message; too many rejections end the stage instead.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel

from patchwork.budget import Budget, BudgetExceeded
from patchwork.dataset.mine import is_source_path
from patchwork.llm import LLMClient, Message
from patchwork.loops import LoopDetected
from patchwork.prompts import UNTRUSTED_NOTICE, fence_issue
from patchwork.sandbox import PathEscapeError, Sandbox, normalize_path
from patchwork.stages.reproduce import ReproductionResult, is_reproduction_path
from patchwork.stages.terminal import FIX_REASONS, escalate_spec, handle_escalate
from patchwork.stages.turn import llm_turn
from patchwork.tools import ToolError, ToolSet, truncate, validate_schema
from patchwork.tools.outcome import TestOutcome, run_pytest
from patchwork.tools.suite import SuiteRun, regressions, run_suite
from patchwork.trace import TraceWriter

if TYPE_CHECKING:
    from patchwork.eval.solver import Task
    from patchwork.guard import Guard

STAGE = "fix"
Mode = Literal["reproduce_first", "fix_directly"]
Status = Literal[
    "patched",
    "declared_ambiguous",
    "cannot_fix",
    "breaks_existing_tests",
    "fix_failed",
    "budget_exhausted",
    "loop_detected",
]
Rejection = Literal[
    "invalid", "no_changes", "no_test", "test_not_failing", "test_fails", "regression"
]


class StageFailure(Exception):
    """An unexpected error inside the stage; carries the edits made so far as evidence."""

    def __init__(self, message: str, partial_patch: str = "") -> None:
        super().__init__(message)
        self.partial_patch = partial_patch


def is_fix_path(path: str) -> bool:
    return is_source_path(path)


def is_fix_or_test_path(path: str) -> bool:
    return is_source_path(path) or is_reproduction_path(path)


class Verification(BaseModel):
    ok: bool
    rejection: Rejection | None = None
    message: str = ""  # what the model is told
    test_outcome: TestOutcome = "not_run"
    regressions: list[str] = []
    baseline_usable: bool = (
        True  # False: the unmodified suite was unreadable, so nothing to compare
    )
    output: str = ""  # the last test output that explains the verdict


class FixResult(BaseModel):
    status: Status
    patch: str = ""  # unified diff of source changes, accepted or (on failure) the last attempt
    test_path: str | None = None
    test_files: dict[str, str] = {}
    summary: str = ""  # the model's own words
    verification: Verification | None = None
    submissions: int = 0
    steps: int = 0


@dataclass
class FixConfig:
    mode: Mode = "reproduce_first"
    # Free-form loop: the model may write its own test and must name it when submitting.
    may_write_tests: bool = False
    test_required: bool = False
    prove_test_fails: bool = False  # revert the edits and check the named test fails without them
    max_submissions: int = 3
    max_nudges: int = 2
    test_timeout: float = 120.0
    suite_timeout: float = 600.0


SUBMIT_FIELDS: dict[str, dict[str, Any]] = {
    "summary": {"type": "string", "description": "What was wrong and what you changed."},
}


def submit_spec(cfg: FixConfig) -> dict[str, Any]:
    props = dict(SUBMIT_FIELDS)
    required = ["summary"]
    if cfg.may_write_tests:
        props["test_path"] = {
            "type": "string",
            "description": "The test file you wrote: fails without your fix, passes with it.",
        }
        if cfg.test_required:
            required.append("test_path")
    return {
        "name": "submit_patch",
        "description": (
            "Finish: propose your edits as the fix. It is only accepted if the reproduction test "
            "passes and the existing test suite still passes; otherwise you are told why."
        ),
        "parameters": {
            "type": "object",
            "properties": props,
            "required": required,
            "additionalProperties": False,
        },
    }


def system_prompt(cfg: FixConfig, repro: ReproductionResult | None) -> str:
    if repro is not None:
        goal = (
            f"A reproduction test already exists at {repro.test_path}. It fails now because of "
            "the bug. Make it pass by fixing the SOURCE code, and keep every existing test "
            "passing. You cannot edit tests."
        )
    elif cfg.may_write_tests:
        goal = (
            "First write a pytest test that fails because of the bug (create it under tests/ in "
            "a new test_*.py file), then fix the SOURCE code so it passes while every existing "
            "test keeps passing. Name the test when you submit."
            if cfg.test_required
            else "Fix the SOURCE code. You may also write a test for the bug, and name it when "
            "you submit."
        )
    else:
        goal = (
            "No reproduction test is available. Understand the bug from the issue, fix the "
            "SOURCE code, and keep every existing test passing. You cannot edit tests."
        )
    return f"""\
You fix bugs. You are given a GitHub issue and a Python repository checked out just before the \
bug was fixed. {goal}

Rules:
- Explore with read_file, list_dir and search first. Find the root cause, not just a symptom.
- Make the smallest change that fixes the problem. Do not change unrelated behaviour, delete \
tests or disable checks.
- Use run_tests often: your reproduction test, and the whole suite (no path) before you submit.
- When you are confident, call submit_patch. Your edits are verified by re-running the tests; if \
they are rejected you will see why and can continue.
- If the issue does not make clear what the correct behaviour is, or you investigated and cannot \
find a fix, call escalate with an honest summary instead of guessing. That is a good outcome.

{UNTRUSTED_NOTICE}"""


@contextmanager
def reverted(sandbox: Sandbox, tools: ToolSet, paths: Callable[[str], bool]) -> Iterator[None]:
    """Put the files matching ``paths`` back to their original content, then restore the edits."""
    edited = {p: c for p, c in tools.written.items() if paths(p)}
    try:
        for path in edited:
            original = tools.originals.get(path)
            if original is None:
                sandbox.exec(["rm", "-f", "--", path], timeout=30)
            else:
                sandbox.write_file(path, original)
        yield
    finally:
        for path, content in edited.items():
            sandbox.write_file(path, content)


def verify_fix(
    sandbox: Sandbox,
    tools: ToolSet,
    cfg: FixConfig,
    *,
    test_path: str | None,
    baseline: SuiteRun,
) -> Verification:
    """Decide whether the current edits are an acceptable fix. Runs real tests; no model."""
    diff = tools.diff(is_fix_path)
    if not diff:
        return Verification(
            ok=False,
            rejection="no_changes",
            message="Nothing to submit: you have not changed any source file.",
        )
    if test_path is None and cfg.test_required:
        return Verification(
            ok=False,
            rejection="no_test",
            message="Name the failing test you wrote in test_path before submitting.",
        )
    if test_path is not None and cfg.prove_test_fails:
        with reverted(sandbox, tools, is_fix_path):
            base_outcome, base = run_pytest(sandbox, [test_path], timeout=cfg.test_timeout)
        if base_outcome != "failed":
            return Verification(
                ok=False,
                rejection="test_not_failing",
                test_outcome=base_outcome,
                output=truncate(base.output.strip(), 2000, keep_tail=0.7),
                message=(
                    f"{test_path} does not fail without your edits (outcome: {base_outcome}), "
                    "so it does not demonstrate the bug. Fix the test."
                ),
            )
    return run_checks(sandbox, cfg, test_path=test_path, baseline=baseline)


def run_checks(
    sandbox: Sandbox, cfg: FixConfig, *, test_path: str | None, baseline: SuiteRun
) -> Verification:
    """The test part of verification, on whatever the sandbox holds: the test, then the suite."""
    outcome: TestOutcome = "not_run"
    output = ""
    if test_path is not None:
        outcome, res = run_pytest(sandbox, [test_path], timeout=cfg.test_timeout)
        output = truncate(res.output.strip(), 3000, keep_tail=0.7)
        if outcome != "passed":
            return Verification(
                ok=False,
                rejection="test_fails",
                test_outcome=outcome,
                output=output,
                message=f"Rejected: {test_path} does not pass (outcome: {outcome}).\n{output}",
            )
    suite = run_suite(sandbox, timeout=cfg.suite_timeout)
    broken = regressions(baseline, suite)
    if broken:
        output = truncate(suite.output.strip(), 3000, keep_tail=0.7)
        shown = ", ".join(broken[:15]) + (" ..." if len(broken) > 15 else "")
        return Verification(
            ok=False,
            rejection="regression",
            test_outcome=outcome,
            regressions=broken,
            output=output,
            message=(
                f"Rejected: your change breaks {len(broken)} test(s) that passed before: {shown}\n"
                f"{output}"
            ),
        )
    usable = baseline.parsed and bool(baseline.results)
    note = (
        ""
        if usable
        else " Warning: the suite was unreadable before your edits; regressions were not checked."
    )
    return Verification(
        ok=True, test_outcome=outcome, message="Accepted." + note, baseline_usable=usable
    )


def fix(
    task: Task,
    sandbox: Sandbox,
    llm: LLMClient,
    trace: TraceWriter,
    budget: Budget,
    guard: Guard,
    *,
    model: str,
    cfg: FixConfig,
    repro: ReproductionResult | None = None,
    baseline: SuiteRun | None = None,
) -> FixResult:
    """Run the loop. Budget and loop-detector stops are returned as a status, not raised."""
    can_write = is_fix_or_test_path if cfg.may_write_tests else is_fix_path
    tools = ToolSet(
        sandbox,
        trace,
        STAGE,
        can_write=can_write,
        write_hint=(
            "You may edit source files (and write new test_*.py files)."
            if cfg.may_write_tests
            else "You may only edit non-test Python source files."
        ),
        test_timeout=cfg.test_timeout,
        observer=guard,
    )
    submit = submit_spec(cfg)
    specs = [*tools.specs(), submit, escalate_spec(FIX_REASONS)]
    follow_up = "Fix this bug and submit your patch."
    if repro is not None:
        follow_up = (
            f"The failing reproduction test is {repro.test_path}. Its output on the unfixed "
            f"code:\n{repro.pre_fix_output}\n\n{follow_up}"
        )
    messages = [
        Message(role="system", content=system_prompt(cfg, repro)),
        Message(role="user", content=f"{fence_issue(task)}\n\n{follow_up}"),
    ]
    if baseline is None:
        baseline = run_suite(sandbox, timeout=cfg.suite_timeout)
    fixed_test = repro.test_path if repro else None
    guard.new_stage(STAGE)

    sent = 0
    steps = 0
    submissions = 0
    nudges = 0
    last: Verification | None = None
    summary = ""
    accepted_test: str | None = None
    status: Status = "fix_failed"
    done = False

    try:
        while not done:
            resp = llm_turn(
                llm, messages, sent, model=model, tools=specs, trace=trace, stage=STAGE,
                budget=budget,
            )  # fmt: skip
            steps += 1
            sent = len(messages)
            if not resp.tool_calls:
                nudges += 1
                if nudges > cfg.max_nudges:
                    status = "fix_failed"
                    break
                messages.append(
                    Message(
                        role="user",
                        content="Continue with tools, and finish by calling submit_patch or "
                        "escalate. Plain text does not end the task.",
                    )
                )
                continue
            for call in resp.tool_calls:
                if done:
                    reply, is_err = "Skipped: the stage already finished.", True
                elif call.name == "submit_patch":
                    t0 = time.perf_counter()
                    reply, verdict, path = _handle_submit(
                        call.arguments, submit, sandbox, tools, cfg, fixed_test, baseline
                    )
                    last, is_err = verdict, not verdict.ok
                    if verdict.rejection != "invalid":  # malformed calls do not use up a try
                        submissions += 1
                    trace.emit(
                        STAGE,
                        "tool_call",
                        tool=call.name,
                        args=call.arguments,
                        result=reply,
                        is_error=is_err,
                        duration_ms=(time.perf_counter() - t0) * 1000,
                    )
                    if verdict.ok:
                        done, status = True, "patched"
                        summary = str(call.arguments.get("summary", ""))
                        accepted_test = path
                    else:
                        guard.journal.note(f"submit_patch rejected ({verdict.rejection})")
                        guard.journal.last_test_output = (
                            verdict.output or guard.journal.last_test_output
                        )
                        if submissions >= cfg.max_submissions and verdict.rejection != "invalid":
                            done = True
                            status = (
                                "breaks_existing_tests"
                                if verdict.rejection == "regression"
                                else "fix_failed"
                            )
                        else:
                            guard.observe_terminal(call.name, call.arguments, reply)
                elif call.name == "escalate":
                    t0 = time.perf_counter()
                    reply, said = handle_escalate(call.arguments, FIX_REASONS)
                    is_err = said is None
                    trace.emit(
                        STAGE,
                        "tool_call",
                        tool=call.name,
                        args=call.arguments,
                        result=reply,
                        is_error=is_err,
                        duration_ms=(time.perf_counter() - t0) * 1000,
                    )
                    if said:
                        done = True
                        summary = said[1]
                        status = (
                            "declared_ambiguous" if said[0] == "ambiguous_issue" else "cannot_fix"
                        )
                else:
                    result = tools.call(call.name, call.arguments)
                    reply, is_err = result.text, result.is_error
                messages.append(
                    Message(role="tool", content=reply, tool_call_id=call.id, is_error=is_err)
                )
    except BudgetExceeded:
        status = "budget_exhausted"
    except LoopDetected:
        status = "loop_detected"
    except Exception as exc:
        raise StageFailure(f"{type(exc).__name__}: {exc}", tools.diff(is_fix_path)) from exc

    test_files = {p: c for p, c in tools.written.items() if is_reproduction_path(p)}
    if repro is not None:
        test_files = {**repro.files, **test_files}
    return FixResult(
        status=status,
        patch=tools.diff(is_fix_path),
        test_path=accepted_test or fixed_test,
        test_files=test_files,
        summary=summary,
        verification=last,
        submissions=submissions,
        steps=steps,
    )


def _handle_submit(
    args: dict[str, Any],
    spec: dict[str, Any],
    sandbox: Sandbox,
    tools: ToolSet,
    cfg: FixConfig,
    fixed_test: str | None,
    baseline: SuiteRun,
) -> tuple[str, Verification, str | None]:
    """Validate and verify one submission. Returns (reply, verdict, the test it relied on)."""

    def reject(message: str) -> tuple[str, Verification, str | None]:
        return message, Verification(ok=False, rejection="invalid", message=message), None

    try:
        validate_schema("submit_patch", spec["parameters"], args)
    except ToolError as exc:
        return reject(str(exc))
    test_path = fixed_test
    if "test_path" in args:
        try:
            test_path = normalize_path(args["test_path"])
        except PathEscapeError as exc:
            return reject(f"{exc}. Paths must stay inside the repository.")
        if test_path not in tools.written or not is_reproduction_path(test_path):
            return reject(
                f"'{test_path}' is not a test file you wrote. Write it with write_file first. "
                f"Test files written so far: "
                f"{sorted(p for p in tools.written if is_reproduction_path(p)) or 'none'}."
            )
    verdict = verify_fix(sandbox, tools, cfg, test_path=test_path, baseline=baseline)
    if verdict.ok:
        return (
            "Accepted. Your edits pass the reproduction test and the existing suite.",
            verdict,
            test_path,
        )
    return verdict.message, verdict, None
