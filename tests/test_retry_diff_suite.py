import subprocess

import pytest

from patchwork.sandbox import LocalSandbox, SandboxError
from patchwork.tools import retry, unified_diff
from patchwork.tools.suite import SuiteRun, parse_junit, regressions, run_suite


def test_retry_backs_off_then_succeeds():
    delays, calls = [], []

    def flaky():
        calls.append(1)
        if len(calls) < 3:
            raise SandboxError("docker hiccup")
        return "ok"

    assert retry(flaky, retry_on=(SandboxError,), sleep=delays.append, base_delay=1.0) == "ok"
    assert delays == [1.0, 2.0]


def test_retry_gives_up_and_reraises():
    def always():
        raise SandboxError("down")

    with pytest.raises(SandboxError):
        retry(always, retry_on=(SandboxError,), attempts=2, sleep=lambda _: None)


def test_retry_skips_never_retry_errors():
    calls = []

    def bad():
        calls.append(1)
        raise ValueError("bad path")

    with pytest.raises(ValueError):
        retry(bad, retry_on=(Exception,), never_retry=(ValueError,), sleep=lambda _: None)
    assert len(calls) == 1


def _apply(tmp_path, files, patch):
    root = tmp_path / "repo"
    root.mkdir()
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)
    with LocalSandbox(root) as sb:
        sb.apply_patch(patch)
        return {n: sb.read_file(n) for n in [*files, *{"new.py"}] if (sb.root / n).exists()}


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ("a\nb\nc\n", "a\nB\nc\n"),
        ("a\nb\nc", "a\nb\nc\nd\n"),  # no trailing newline before
        ("a\nb\nc\n", "a\nb\nc"),  # and after
        ("", "x\n"),
    ],
)
def test_diff_applies_with_git(tmp_path, before, after):
    patch = unified_diff("m.py", before, after)
    assert _apply(tmp_path, {"m.py": before}, patch)["m.py"] == after


def test_diff_for_new_file_and_identical_content(tmp_path):
    patch = unified_diff("new.py", None, "print(1)\n")
    assert "new file mode" in patch
    assert _apply(tmp_path, {"keep.py": "x\n"}, patch)["new.py"] == "print(1)\n"
    assert unified_diff("m.py", "same\n", "same\n") == ""


JUNIT = """<testsuites><testsuite>
<testcase classname="tests.test_a" name="test_ok"/>
<testcase classname="tests.test_a" name="test_bad"><failure message="x"/></testcase>
<testcase classname="tests.test_a" name="test_err"><error message="x"/></testcase>
<testcase classname="tests.test_a" name="test_skip"><skipped/></testcase>
</testsuite></testsuites>"""


def test_parse_junit():
    assert parse_junit(JUNIT) == {
        "tests.test_a::test_ok": "passed",
        "tests.test_a::test_bad": "failed",
        "tests.test_a::test_err": "failed",
        "tests.test_a::test_skip": "skipped",
    }
    with pytest.raises(ValueError):
        parse_junit("<not xml")


def test_regressions_ignore_tests_that_already_failed():
    base = SuiteRun("failed", {"a": "passed", "b": "failed", "c": "passed"}, parsed=True)
    now = SuiteRun("failed", {"a": "passed", "b": "failed", "c": "failed"}, parsed=True)
    assert regressions(base, now) == ["c"]
    assert regressions(base, now, ignore={"c"}) == []
    gone = SuiteRun("error", {}, parsed=False)
    assert "no readable results" in regressions(base, gone)[0]
    vanished = SuiteRun("passed", {"a": "passed", "b": "failed"}, parsed=True)
    assert regressions(base, vanished) == ["c"]


def test_run_suite_reads_junit_from_a_real_pytest_run(tmp_path):
    (tmp_path / "t").mkdir()
    (tmp_path / "t" / "test_x.py").write_text(
        "def test_a():\n    assert True\n\n\ndef test_b():\n    assert False\n"
    )
    subprocess.run(["true"], check=True)
    with LocalSandbox(tmp_path / "t") as sb:
        run = run_suite(sb)
    assert run.outcome == "failed" and run.parsed
    assert run.passed_ids == {"test_x::test_a"}
