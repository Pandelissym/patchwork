"""What a run produces: a proposed patch or an escalation, never anything else (ADR 0011)."""

from __future__ import annotations

from typing import Any, Literal, Self

from pydantic import BaseModel, Field, model_validator

from patchwork.stages.reproduce import ReproductionResult
from patchwork.tools import ToolResult, truncate

ReasonCode = Literal[
    "no_valid_reproduction",  # no failing test after the allowed attempts
    "breaks_existing_tests",  # a fix that passes the new test but regresses the suite
    "fix_failed",  # no fix that passes verification was found
    "ambiguous_issue",  # the model declared the expected behaviour unclear
    "budget_exhausted",
    "loop_detected",
    "stage_error",  # an uncaught exception in a stage
]

REASON_TEXT: dict[str, str] = {
    "no_valid_reproduction": "Could not write a test that fails because of the reported bug.",
    "breaks_existing_tests": "The only fixes found pass the new test but break existing tests.",
    "fix_failed": "Could not find a fix that passes verification.",
    "ambiguous_issue": "The issue does not say clearly enough what the correct behaviour is.",
    "budget_exhausted": "Stopped because a per-issue budget limit was reached.",
    "loop_detected": "Stopped because the agent was going in circles.",
    "stage_error": "A stage failed with an unexpected error.",
}


class Evidence(BaseModel):
    stage: str = ""  # the stage that was running when the run stopped
    attempts: list[str] = Field(default_factory=list)  # what was tried, oldest first
    last_test_output: str = ""
    partial_patch: str = ""  # the source changes in the working tree when it stopped
    cost: dict[str, Any] = Field(default_factory=dict)  # budget snapshot: steps, tokens, usd, s


class Escalation(BaseModel):
    reason: ReasonCode
    summary: str  # for a human: what happened and why it stopped
    evidence: Evidence = Field(default_factory=Evidence)


class Patch(BaseModel):
    diff: str  # unified diff of source changes; applies to the base snapshot with ``git apply``
    summary: str = ""
    test_path: str | None = None  # the agent's own reproduction test, if it wrote one
    test_files: dict[str, str] = Field(default_factory=dict)  # every test file it wrote


class Outcome(BaseModel):
    """Exactly one of ``patch`` and ``escalation`` is set, matching ``kind``."""

    kind: Literal["patch", "escalation"]
    patch: Patch | None = None
    escalation: Escalation | None = None
    reproduction: ReproductionResult | None = None
    orchestrator: str = ""
    mode: str = ""

    @model_validator(mode="after")
    def _exactly_one(self) -> Self:
        if (self.kind == "patch") != (self.patch is not None) or (
            (self.kind == "escalation") != (self.escalation is not None)
        ):
            raise ValueError("an outcome is exactly one of a patch or an escalation")
        return self


def describe_call(name: str, args: dict[str, Any]) -> str:
    """A short, one-line account of a tool call for the evidence trail."""
    if name in ("read_file", "write_file", "edit_file", "list_dir"):
        return f"{name} {args.get('path', '.')}"
    if name == "search":
        return f"search /{args.get('pattern', '')}/"
    if name == "run_tests":
        return f"run_tests {args.get('path', '') or '(whole suite)'}"
    return name


class Journal:
    """Remembers what the agent did, so an escalation can say what was tried."""

    def __init__(self, keep: int = 60) -> None:
        self.keep = keep
        self.actions: list[str] = []
        self.last_test_output = ""
        self.stage = ""

    def record(self, name: str, args: dict[str, Any], result: ToolResult) -> None:
        line = describe_call(name, args) + (" -> error" if result.is_error else "")
        if name == "run_tests":
            self.last_test_output = result.text
            if result.text:
                line += " -> " + result.text.splitlines()[0]
        self.note(line)

    def note(self, line: str) -> None:
        self.actions.append(line)
        self.actions = self.actions[-self.keep :]

    def evidence(self, *, partial_patch: str, cost: dict[str, Any]) -> Evidence:
        return Evidence(
            stage=self.stage,
            attempts=list(self.actions),
            last_test_output=truncate(self.last_test_output.strip(), 3000, keep_tail=0.7),
            partial_patch=partial_patch,  # never truncated: the evaluator applies it
            cost=cost,
        )
