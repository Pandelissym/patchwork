import pytest

from patchwork.escalation import Escalation, Evidence, Outcome, Patch
from patchwork.eval.repro_check import ReproCheck
from patchwork.eval.resolution import Resolution
from patchwork.eval.runner import IssueResult
from patchwork.failures import (
    Category,
    ManualTag,
    count_categories,
    effective_tag,
    load_manual_tags,
    suggest_failure,
)

DIFF = "--- a/src/x.py\n+++ b/src/x.py\n@@ -1 +1 @@\n-a\n+b\n"
OTHER = DIFF.replace("src/x.py", "src/other.py")


def row(outcome=None, resolution=None, **kw):
    return IssueResult(
        id="r__x-1", repo="r/x", split="dev", gold_files=["src/x.py"], solved=True,
        outcome=outcome, resolution=resolution, **kw,
    )  # fmt: skip


def patch(diff=DIFF):
    return Outcome(kind="patch", patch=Patch(diff=diff))


def esc(reason, **evidence):
    return Outcome(
        kind="escalation",
        escalation=Escalation(reason=reason, summary="s", evidence=Evidence(**evidence)),
    )


def res(**kw):
    base = {
        "evaluable": True, "resolved": False, "reason": "r", "applied": True,
        "n_fail_to_pass": 2, "n_fail_to_pass_passed": 0,
    }  # fmt: skip
    return Resolution(**(base | kw))


CASES = [
    (patch(), res(resolved=True), None),
    (patch(), res(regressions=["t::a"]), Category.FIX_BROKE_EXISTING),
    (patch(OTHER), res(), Category.WRONG_LOCALIZATION),
    (patch(), res(n_fail_to_pass_passed=1), Category.FIX_TOO_NARROW),
    (patch(), res(repro_passed=False, n_fail_to_pass_passed=2), Category.REPRO_WRONG_REASON),
    (patch(), res(output="Command timed out"), Category.FLAKY_OR_SLOW_SUITE),
    (patch(), res(applied=False), Category.UNCLASSIFIED),
    (patch(), res(evaluable=False), Category.INFRASTRUCTURE),
    (esc("stage_error"), res(), Category.INFRASTRUCTURE),
    (esc("budget_exhausted"), res(), Category.BUDGET_EXHAUSTED),
    (esc("loop_detected"), res(), Category.STUCK_IN_LOOP),
    (esc("ambiguous_issue"), res(), Category.MISREAD_ISSUE),
    (esc("no_valid_reproduction"), res(), Category.MISREAD_ISSUE),
    (esc("breaks_existing_tests"), res(), Category.FIX_BROKE_EXISTING),
    (esc("fix_failed", partial_patch=OTHER), res(), Category.WRONG_LOCALIZATION),
    (esc("fix_failed", partial_patch=DIFF), res(), Category.FIX_TOO_NARROW),
    (esc("fix_failed"), res(resolved=True), Category.UNNECESSARY_ESCALATION),
    (esc("budget_exhausted"), res(resolved=True), Category.BUDGET_EXHAUSTED),
    (esc("fix_failed", last_test_output="suite timed out"), res(), Category.FLAKY_OR_SLOW_SUITE),
]


@pytest.mark.parametrize(("outcome", "resolution", "expected"), CASES)
def test_suggestions(outcome, resolution, expected):
    tag = suggest_failure(row(outcome, resolution))
    assert (tag.category if tag else None) == expected
    if tag:
        assert tag.source == "suggested" and tag.confidence is not None


def test_invalid_reproduction_on_an_unresolved_patch_is_suggested():
    r = row(patch(), res(), repro_check=ReproCheck(valid=False, reason="does not fail on base"))
    assert suggest_failure(r).category == Category.REPRO_WRONG_REASON


def test_runs_not_solved_end_to_end_get_no_tag():
    assert suggest_failure(IssueResult(id="a", repo="r", split="dev", gold_files=[])) is None


def test_budget_note_says_whether_it_was_making_progress():
    assert "no visible progress" in suggest_failure(row(esc("budget_exhausted"), res())).note
    with_patch = esc("budget_exhausted", partial_patch=DIFF)
    assert "made visible progress" in suggest_failure(row(with_patch, res())).note


def test_manual_tags_override_and_most_specific_wins(tmp_path):
    f = tmp_path / "failures.toml"
    f.write_text(
        '[[tag]]\nissue = "r__x-1"\ncategory = "misread_issue"\nnote = "any arm"\n'
        '[[tag]]\nissue = "r__x-1"\ncategory = "fix_too_narrow"\narm = "fsm"\nrep = 1\n'
    )
    manual = load_manual_tags(f)
    r = row(patch(), res(regressions=["t"]))
    r.failure = suggest_failure(r)
    assert effective_tag(r, "loop", 0, manual).category == Category.MISREAD_ISSUE
    t = effective_tag(r, "fsm", 1, manual)
    assert (t.category, t.source) == (Category.FIX_TOO_NARROW, "manual")
    assert effective_tag(r, "loop", 0, []).source == "suggested"


def test_manual_tag_file_errors_are_loud(tmp_path):
    assert load_manual_tags(tmp_path / "missing.toml") == []
    bad = tmp_path / "failures.toml"
    bad.write_text('[[tag]]\nissue = "a"\ncategory = "made_up"\n')
    with pytest.raises(ValueError, match="tag #1"):
        load_manual_tags(bad)
    bad.write_text("not toml [")
    with pytest.raises(ValueError):
        load_manual_tags(bad)


def test_counts_include_every_category():
    counts = count_categories([None, row(patch(), res(regressions=["t"])).failure])
    assert set(counts) == {c.value for c in Category} and sum(counts.values()) == 0
    t = suggest_failure(row(patch(), res(regressions=["t"])))
    assert count_categories([t, t])["fix_broke_existing"] == 2
    assert ManualTag(issue="a", category="misread_issue").rep is None
