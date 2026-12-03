"""Reproduce stage: an LLM tool-calling loop that writes a failing test for an issue.

The agent sees the issue text (a ``Task``) and the repo through the sandbox tools, and may only
write test files. It ends by calling ``submit_reproduction``; the stage then runs the test itself,
and only accepts a submission whose test fails on the unfixed code. Whether it fails *for the
right reason* is decided later by the reproduction check, which has the real fix.
"""

from __future__ import annotations

import time
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel

from patchwork.budget import Budget, BudgetExceeded
from patchwork.dataset.mine import is_test_path
from patchwork.llm import LLMClient, Message, Usage
from patchwork.loops import LoopDetected
from patchwork.prompts import UNTRUSTED_NOTICE, fence_issue
from patchwork.sandbox import PathEscapeError, Sandbox, normalize_path
from patchwork.stages.terminal import AMBIGUOUS, escalate_spec, handle_escalate
from patchwork.stages.turn import llm_turn
from patchwork.tools import ToolSet, truncate
from patchwork.tools.outcome import TestOutcome, run_pytest
from patchwork.trace import TraceWriter

if TYPE_CHECKING:
    from patchwork.eval.solver import Task  # eval imports this module, so avoid a cycle
    from patchwork.guard import Guard

STAGE = "reproduce"

SUBMIT_SPEC: dict[str, Any] = {
    "name": "submit_reproduction",
    "description": (
        "Finish: submit the test file that reproduces the bug. The test is run on the unfixed "
        "code and is only accepted if it fails there."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "test_path": {"type": "string", "description": "Path of the test file you wrote."},
            "summary": {"type": "string", "description": "One or two sentences on what it checks."},
        },
        "required": ["test_path", "summary"],
        "additionalProperties": False,
    },
}

SYSTEM_PROMPT = (
    """\
You reproduce bugs. You are given a GitHub issue and a Python repository checked out just before \
the bug was fixed. Write a pytest test that FAILS because of the bug described in the issue and \
would PASS once the bug is fixed.

Rules:
- Explore the code with read_file, list_dir and search before writing the test.
- You may only create or edit test files (for example under tests/ or named test_*.py). You \
cannot change source code, and you must not try to fix the bug.
- The test must assert the correct, expected behaviour from the issue. A test that fails because \
of an import error, a typo or a missing fixture is not a reproduction.
- Run it with run_tests. It has to fail, and the failure should show the bug.
- Keep the test small and deterministic: no network, no sleeping, no randomness.
- When you have a failing test, call submit_reproduction. If it does not fail on the unfixed \
code you will be told and can try again.
- If the issue does not say what the correct behaviour is, and no sensible test can be written \
from it, call escalate (when available) rather than guessing.

"""
    + UNTRUSTED_NOTICE
)

Status = Literal[
    "submitted",
    "no_submission",
    "budget_exhausted",
    "cost_exhausted",
    "loop_detected",
    "declared_ambiguous",
]


class ReproductionResult(BaseModel):
    status: Status
    test_path: str | None = None
    files: dict[str, str] = {}  # every test file the agent wrote, by path
    pre_fix_outcome: TestOutcome = "not_run"
    pre_fix_output: str = ""
    summary: str = ""
    steps: int = 0


def is_reproduction_path(path: str) -> bool:
    """Files a reproduction may touch: ``test_*.py`` / ``*_test.py`` files outside ``src/``.

    ``conftest.py``, ``__init__.py`` and helper modules are refused: pytest imports them
    implicitly and they could patch the code under test.
    """
    p = PurePosixPath(path)
    named = p.name.startswith("test_") or p.name.endswith("_test.py")
    return p.suffix == ".py" and named and is_test_path(path) and p.parts[0] != "src"


def reproduce(
    task: Task,
    sandbox: Sandbox,
    llm: LLMClient,
    trace: TraceWriter,
    *,
    model: str,
    max_steps: int = 20,
    max_cost_usd: float | None = None,
    test_timeout: float = 120.0,
    usage: Usage | None = None,
    budget: Budget | None = None,
    guard: Guard | None = None,
    hint: str = "",
    allow_escalate: bool = False,
) -> ReproductionResult:
    """Run the loop. ``usage`` accumulates tokens and cost, even if the loop later raises.

    With a shared ``budget`` the stage also stops when the run-wide limits are used up, and
    ``guard`` adds loop detection and the evidence journal. ``hint`` carries what earlier
    attempts learned; ``allow_escalate`` lets the model declare the issue ambiguous.
    """
    if budget is None:  # standalone use (the ``agent`` solver): only a dollar cap, as before
        budget = Budget(
            max_steps=None, max_cost_usd=max_cost_usd, max_tokens=None, max_seconds=None
        )
        if usage is not None:
            budget.usage = usage
    tools = ToolSet(
        sandbox,
        trace,
        STAGE,
        can_write=is_reproduction_path,
        write_hint=(
            "Only Python test files may be written (a tests/ directory or test_*.py), "
            "and not conftest.py."
        ),
        test_timeout=test_timeout,
        observer=guard,
    )
    specs = [*tools.specs(), SUBMIT_SPEC, *([escalate_spec(AMBIGUOUS)] if allow_escalate else [])]
    notes = f"\n\nNotes from earlier attempts:\n{hint}" if hint else ""
    messages = [
        Message(role="system", content=SYSTEM_PROMPT),
        Message(
            role="user",
            content=f"{fence_issue(task)}\n\nWrite and submit a failing test for this bug.{notes}",
        ),
    ]
    sent = 0
    status: Status = "budget_exhausted"
    accepted: tuple[str, str] | None = None  # (path, summary)
    declared = ""
    last_output = ""
    steps = 0
    if guard:
        guard.new_stage(STAGE)

    try:
        while steps < max_steps and not accepted and not declared:
            resp = llm_turn(
                llm, messages, sent, model=model, tools=specs, trace=trace, stage=STAGE,
                budget=budget,
            )  # fmt: skip
            steps += 1
            sent = len(messages)
            if not resp.tool_calls:
                status = "no_submission"
                break
            for call in resp.tool_calls:
                if accepted or declared:  # nothing may change after the stage has finished
                    messages.append(
                        Message(
                            role="tool",
                            content="Skipped: the stage already finished.",
                            tool_call_id=call.id,
                            is_error=True,
                        )
                    )
                elif call.name == SUBMIT_SPEC["name"]:
                    t0 = time.perf_counter()
                    reply, verdict = _handle_submit(tools, sandbox, call.arguments, test_timeout)
                    _emit_terminal(trace, call, reply, verdict is None, t0)
                    if verdict:
                        accepted, last_output = verdict, reply
                    elif guard:
                        guard.observe_terminal(call.name, call.arguments, reply)
                    messages.append(
                        Message(
                            role="tool", content=reply, tool_call_id=call.id, is_error=not verdict
                        )
                    )
                elif call.name == "escalate" and allow_escalate:
                    t0 = time.perf_counter()
                    reply, said = handle_escalate(call.arguments, AMBIGUOUS)
                    _emit_terminal(trace, call, reply, said is None, t0)
                    declared = said[1] if said else ""
                    messages.append(
                        Message(role="tool", content=reply, tool_call_id=call.id, is_error=not said)
                    )
                else:
                    result = tools.call(call.name, call.arguments)
                    messages.append(
                        Message(
                            role="tool",
                            content=result.text,
                            tool_call_id=call.id,
                            is_error=result.is_error,
                        )
                    )
            if accepted:
                status = "submitted"
            elif declared:
                status = "declared_ambiguous"
    except BudgetExceeded as exc:
        status = "cost_exhausted" if exc.kind == "cost" else "budget_exhausted"
    except LoopDetected:
        status = "loop_detected"

    if accepted:
        test_path, summary = accepted
        outcome: TestOutcome = "failed"
    else:
        test_path, summary = _fallback_target(tools), declared
        outcome, last_output = "not_run", ""
        if test_path:
            outcome, res = run_pytest(sandbox, [test_path], timeout=test_timeout)
            last_output = res.output
    return ReproductionResult(
        status=status,
        test_path=test_path,
        files=dict(tools.written),
        pre_fix_outcome=outcome,
        pre_fix_output=truncate(last_output.strip(), 3000, keep_tail=0.7),
        summary=summary,
        steps=steps,
    )


def _emit_terminal(trace: TraceWriter, call: Any, reply: str, is_error: bool, t0: float) -> None:
    trace.emit(
        STAGE,
        "tool_call",
        tool=call.name,
        args=call.arguments,
        result=reply,
        is_error=is_error,
        duration_ms=(time.perf_counter() - t0) * 1000,
    )


def _fallback_target(tools: ToolSet) -> str | None:
    """With no accepted submission, report on the last test file the agent wrote."""
    return next(reversed(tools.written), None)


def _handle_submit(
    tools: ToolSet, sandbox: Sandbox, args: dict[str, Any], timeout: float
) -> tuple[str, tuple[str, str] | None]:
    """Validate a submission by running it. Returns (reply for the model, verdict or None)."""
    path, summary = args.get("test_path"), args.get("summary", "")
    if not isinstance(path, str) or not isinstance(summary, str):
        return "submit_reproduction needs string arguments test_path and summary.", None
    try:
        rel = normalize_path(path)
    except PathEscapeError as exc:
        return f"{exc}. Paths must stay inside the repository.", None
    if rel not in tools.written:
        return (
            f"'{rel}' is not a test file you wrote. Write it with write_file first. "
            f"Files written so far: {sorted(tools.written) or 'none'}.",
            None,
        )
    outcome, res = run_pytest(sandbox, [rel], timeout=timeout)
    output = truncate(res.output.strip(), 3000, keep_tail=0.7)
    if outcome != "failed":
        return (
            f"Not accepted: running {rel} on the unfixed code gave outcome '{outcome}', "
            f"but a reproduction must fail because of the bug.\n{output}",
            None,
        )
    return f"Accepted. {rel} fails on the unfixed code:\n{output}", (rel, summary)
