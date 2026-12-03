import pytest

from patchwork.eval.resolution import evaluate_patch
from patchwork.repo import RepoCache
from patchwork.sandbox import LocalSandboxProvider
from tests.helpers import BAD_EDIT, GOOD_EDIT, REPRO_TEST


@pytest.fixture
def snapshot(local_remote, tmp_path):
    root, base, _ = local_remote
    return RepoCache(tmp_path / "cache", remote_template=str(root / "{repo}")).export(
        "acme/widgets", base
    )


@pytest.fixture
def provider():
    return LocalSandboxProvider({"PYTHONPATH": "src"})


def diff_of(snapshot, edit):
    from patchwork.tools.diff import unified_diff

    before = (snapshot / edit["path"]).read_text()
    return unified_diff(
        edit["path"], before, before.replace(edit["old_string"], edit["new_string"])
    )


def test_the_real_fix_resolves_the_issue(real_issue, snapshot, provider):
    issue = real_issue()
    res = evaluate_patch(issue.fix_patch, issue, snapshot, provider)
    assert res.evaluable and res.resolved and res.reason == "resolved"
    assert res.n_fail_to_pass == 1 and res.n_fail_to_pass_passed == 1
    assert res.n_pass_to_pass >= 1


def test_an_equivalent_agent_patch_resolves_it_with_its_own_test(real_issue, snapshot, provider):
    issue = real_issue()
    res = evaluate_patch(
        diff_of(snapshot, GOOD_EDIT),
        issue,
        snapshot,
        provider,
        test_files={"tests/test_repro.py": REPRO_TEST},
        test_path="tests/test_repro.py",
    )
    assert res.resolved and res.repro_passed is True


def test_a_patch_that_breaks_an_existing_test_is_not_resolved(real_issue, snapshot, provider):
    issue = real_issue()
    res = evaluate_patch(diff_of(snapshot, BAD_EDIT), issue, snapshot, provider)
    assert res.evaluable and not res.resolved
    assert res.regressions == ["tests.test_existing::test_plain_pair"]
    assert "previously passing" in res.reason
    assert res.n_fail_to_pass_passed == 1  # it did fix the target test


def test_a_patch_that_does_not_fix_the_target_test_is_not_resolved(real_issue, snapshot, provider):
    issue = real_issue()
    cosmetic = {
        "path": "src/widgets/colors.py",
        "old_string": "return f'#",
        "new_string": "x = 1\n    return f'#",
    }
    res = evaluate_patch(diff_of(snapshot, cosmetic), issue, snapshot, provider)
    assert not res.resolved and "fail-to-pass" in res.reason


def test_a_patch_that_passes_its_own_test_is_judged_on_the_maintainers_tests_too(
    real_issue, snapshot, provider
):
    issue = real_issue()
    wrong_test = "def test_wrong():\n    assert False\n"
    res = evaluate_patch(
        issue.fix_patch,
        issue,
        snapshot,
        provider,
        test_files={"tests/test_wrong.py": wrong_test},
        test_path="tests/test_wrong.py",
    )
    assert res.repro_passed is False and not res.resolved
    assert "reproduction test" in res.reason


def test_patch_that_does_not_apply_or_is_empty(real_issue, snapshot, provider):
    issue = real_issue()
    garbage = "diff --git a/nope.py b/nope.py\n--- a/nope.py\n+++ b/nope.py\n@@ -1 +1 @@\n-a\n+b\n"
    res = evaluate_patch(garbage, issue, snapshot, provider)
    assert res.applied is False and not res.resolved and res.evaluable
    empty = evaluate_patch("  \n", issue, snapshot, provider)
    assert empty.reason == "no patch" and empty.evaluable and not empty.resolved


def test_issue_without_ground_truth_tests_is_not_evaluable(real_issue, snapshot, provider):
    issue = real_issue(test_patch="")
    res = evaluate_patch(issue.fix_patch, issue, snapshot, provider)
    assert not res.evaluable and not res.resolved


def test_broken_reference_fix_is_reported_not_raised(real_issue, snapshot, provider):
    issue = real_issue(fix_patch="not a patch")
    res = evaluate_patch(diff_of(snapshot, GOOD_EDIT), issue, snapshot, provider)
    assert not res.evaluable and "real fix does not apply" in res.reason


def test_empty_patch_on_unjudgeable_issue_is_not_evaluable(real_issue, snapshot, provider):
    res = evaluate_patch("", real_issue(test_patch=""), snapshot, provider)
    assert not res.evaluable


def test_patch_conflicting_with_test_patch_is_unresolved_not_an_error(
    real_issue, snapshot, provider
):
    issue = real_issue()
    edit = {"path": "tests/test_parser.py", "old_string": "assert True", "new_string": "assert 1"}
    res = evaluate_patch(diff_of(snapshot, edit), issue, snapshot, provider)
    assert res.evaluable and not res.resolved and "conflicts" in res.reason
