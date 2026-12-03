"""Failure taxonomy: why a run did not resolve its issue (ADR 0015).

The categories are the proposal's starting list plus four additions that the runs themselves
force (a loop, an unnecessary escalation, infrastructure trouble, "none of these"). The
auto-tagger is a *suggestion* from heuristics over the result row, and says how sure it is. A
person's tag in ``failures.toml`` always overrides it; the report marks which is which.
"""

from __future__ import annotations

import re
import tomllib
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, ConfigDict

if TYPE_CHECKING:
    from patchwork.eval.runner import IssueResult


class Category(StrEnum):
    MISREAD_ISSUE = "misread_issue"
    WRONG_LOCALIZATION = "wrong_localization"
    REPRO_WRONG_REASON = "repro_wrong_reason"
    FIX_TOO_NARROW = "fix_too_narrow"
    FIX_BROKE_EXISTING = "fix_broke_existing"
    FLAKY_OR_SLOW_SUITE = "flaky_or_slow_suite"
    BUDGET_EXHAUSTED = "budget_exhausted"
    # Additions to the proposal's list:
    STUCK_IN_LOOP = "stuck_in_loop"
    UNNECESSARY_ESCALATION = "unnecessary_escalation"
    INFRASTRUCTURE = "infrastructure"
    UNCLASSIFIED = "unclassified"


DESCRIPTIONS: dict[Category, str] = {
    Category.MISREAD_ISSUE: "Misread the issue or the expected behaviour",
    Category.WRONG_LOCALIZATION: "Localized the wrong file or function",
    Category.REPRO_WRONG_REASON: "Reproduction test failed or passed for the wrong reason",
    Category.FIX_TOO_NARROW: "Fix too narrow (passes the new test, misses the real cause)",
    Category.FIX_BROKE_EXISTING: "Fix broke existing behaviour",
    Category.FLAKY_OR_SLOW_SUITE: "Flaky or slow test suite misled the agent",
    Category.BUDGET_EXHAUSTED: "Budget exhausted",
    Category.STUCK_IN_LOOP: "Stopped because the agent was going in circles",
    Category.UNNECESSARY_ESCALATION: "Escalated while holding a resolving patch",
    Category.INFRASTRUCTURE: "Stage error, or the evaluator could not judge the run",
    Category.UNCLASSIFIED: "None of the above",
}


class FailureTag(BaseModel):
    category: Category
    source: Literal["suggested", "manual"] = "suggested"
    confidence: Literal["low", "medium", "high"] | None = None  # suggestions only
    note: str = ""


def _patched_files(diff: str) -> set[str]:
    return {m.group(1) for m in re.finditer(r"^\+\+\+ b/(\S+)", diff, re.M)}


def _suggest(
    category: Category, confidence: Literal["low", "medium", "high"], note: str
) -> FailureTag:
    return FailureTag(category=category, source="suggested", confidence=confidence, note=note)


_TIMEOUT = re.compile(r"timed out|timeout", re.I)


def suggest_failure(row: IssueResult) -> FailureTag | None:
    """A suggested category for a run that did not resolve, or ``None`` if it did or was not run
    end to end. Heuristics only: every suggestion is a guess to be confirmed by hand."""
    out, res = row.outcome, row.resolution
    if not row.solved or out is None:
        return None
    if res and res.resolved and out.kind == "patch":
        return None
    esc = out.escalation
    if "solve" in row.errors or (esc and esc.reason == "stage_error"):
        return _suggest(Category.INFRASTRUCTURE, "high", row.errors.get("solve", "stage error"))
    if "evaluate" in row.errors or res is None or not res.evaluable:
        why = row.errors.get("evaluate") or (res.reason if res else "no verdict")
        return _suggest(Category.INFRASTRUCTURE, "medium", f"the evaluator could not judge: {why}")

    if esc is not None:
        have_fix = bool(res.resolved)
        held = " (a resolving patch was in hand)" if have_fix else ""
        if esc.reason == "budget_exhausted":
            progress = bool(esc.evidence.partial_patch.strip()) or bool(
                row.repro_check and row.repro_check.valid
            )
            note = "made visible progress" if progress else "no visible progress"
            return _suggest(Category.BUDGET_EXHAUSTED, "high", note + held)
        if esc.reason == "loop_detected":
            return _suggest(Category.STUCK_IN_LOOP, "high", "the loop detector fired" + held)
        if have_fix:
            return _suggest(Category.UNNECESSARY_ESCALATION, "high", f"escalated: {esc.reason}")
        if _TIMEOUT.search(esc.evidence.last_test_output):
            return _suggest(Category.FLAKY_OR_SLOW_SUITE, "low", "a test run timed out")
        if esc.reason == "breaks_existing_tests":
            return _suggest(Category.FIX_BROKE_EXISTING, "medium", "the only fixes broke tests")
        if esc.reason in ("ambiguous_issue", "no_valid_reproduction"):
            return _suggest(Category.MISREAD_ISSUE, "low", esc.reason)
        if esc.reason == "fix_failed":
            touched = _patched_files(esc.evidence.partial_patch)
            if touched and not touched & set(row.gold_files):
                return _suggest(Category.WRONG_LOCALIZATION, "low", "edited other files")
            return _suggest(Category.FIX_TOO_NARROW, "low", "no verified fix found")
        return _suggest(Category.UNCLASSIFIED, "low", esc.reason)

    if out.patch is None or res is None:
        return None
    if not res.applied:
        return _suggest(Category.UNCLASSIFIED, "low", res.reason)
    if _TIMEOUT.search(res.output):
        return _suggest(Category.FLAKY_OR_SLOW_SUITE, "medium", "the evaluator's run timed out")
    if res.regressions:
        return _suggest(
            Category.FIX_BROKE_EXISTING, "high", f"{len(res.regressions)} tests regressed"
        )
    if res.repro_passed is False and res.n_fail_to_pass_passed == res.n_fail_to_pass:
        return _suggest(Category.REPRO_WRONG_REASON, "medium", "its own test does not pass")
    if row.repro_check and not row.repro_check.valid:
        return _suggest(Category.REPRO_WRONG_REASON, "medium", row.repro_check.reason)
    touched = _patched_files(out.patch.diff)
    if touched and not touched & set(row.gold_files):
        return _suggest(Category.WRONG_LOCALIZATION, "medium", "edited none of the fixed files")
    partial = res.n_fail_to_pass_passed > 0
    return _suggest(
        Category.FIX_TOO_NARROW,
        "high" if partial else "medium",
        f"{res.n_fail_to_pass_passed} of {res.n_fail_to_pass} fail-to-pass tests pass",
    )


class ManualTag(BaseModel):
    model_config = ConfigDict(extra="forbid")  # a typo'd key must not widen a tag's scope

    issue: str
    category: Category
    arm: str | None = None  # None: applies to every arm
    rep: int | None = None  # None: applies to every repeat
    note: str = ""


def load_manual_tags(path: Path) -> list[ManualTag]:
    """Read ``failures.toml``; a missing file means no manual tags. Bad entries raise."""
    if not path.exists():
        return []
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise ValueError(f"{path}: {exc}") from exc
    if set(data) - {"tag"}:
        raise ValueError(
            f"{path}: only [[tag]] tables are allowed, found {sorted(set(data) - {'tag'})}"
        )
    tags = []
    for n, entry in enumerate(data.get("tag", []), start=1):
        try:
            tags.append(ManualTag.model_validate(entry))
        except ValueError as exc:
            raise ValueError(f"{path}: tag #{n} is invalid: {exc}") from exc
    return tags


def effective_tag(
    row: IssueResult, arm: str, rep: int, manual: list[ManualTag]
) -> FailureTag | None:
    """A manual tag for this issue/arm/repeat if there is one (the most specific wins), else the
    suggestion. A manual tag applies even to a run the heuristics thought was fine."""
    matches = [
        t for t in manual if t.issue == row.id and t.arm in (None, arm) and t.rep in (None, rep)
    ]
    if matches:
        best = max(matches, key=lambda t: (t.arm is not None) + (t.rep is not None))
        return FailureTag(category=best.category, source="manual", note=best.note)
    return row.failure if row.failure is not None else suggest_failure(row)


def count_categories(tags: list[FailureTag | None]) -> dict[str, int]:
    """Counts per category, every category present (zero included) so the schema is stable."""
    counts = dict.fromkeys((c.value for c in Category), 0)
    for tag in tags:
        if tag is not None:
            counts[tag.category.value] += 1
    return counts
