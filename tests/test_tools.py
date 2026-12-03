from pathlib import Path

import pytest

from patchwork.dataset.mine import is_test_path
from patchwork.sandbox import ExecResult, LocalSandbox
from patchwork.tools import TOOL_SPECS, ToolSet, truncate
from patchwork.trace import TraceWriter, read_trace


@pytest.fixture
def sandbox(tmp_path: Path):
    snap = tmp_path / "snap"
    (snap / "src" / "widgets").mkdir(parents=True)
    (snap / "tests").mkdir()
    (snap / "src" / "widgets" / "__init__.py").write_text("")
    (snap / "src" / "widgets" / "parser.py").write_text(
        "def parse(raw):\n    return raw.split('=')\n\n\ndef other():\n    return 1\n"
    )
    (snap / "tests" / "test_ok.py").write_text("def test_ok():\n    assert True\n")
    sb = LocalSandbox(snap, extra_env={"PYTHONPATH": "src"})
    yield sb
    sb.destroy()


@pytest.fixture
def toolset(sandbox, tmp_path):
    with TraceWriter(tmp_path / "run", "r", "i") as trace:
        yield ToolSet(
            sandbox,
            trace,
            "reproduce",
            can_write=lambda p: is_test_path(p) and not p.endswith("conftest.py"),
            write_hint="Tests only.",
        )


def test_specs_are_json_schema_tool_defs(toolset):
    specs = toolset.specs()
    assert {s["name"] for s in specs} == set(TOOL_SPECS)
    for spec in specs:
        assert spec["description"]
        assert spec["parameters"]["type"] == "object"


def test_read_file_numbers_lines_and_windows(toolset):
    out = toolset.call("read_file", {"path": "src/widgets/parser.py"})
    assert not out.is_error
    assert out.text.startswith("1\tdef parse(raw):")
    window = toolset.call(
        "read_file", {"path": "src/widgets/parser.py", "start_line": 5, "end_line": 5}
    )
    assert window.text.splitlines()[0] == "5\tdef other():"
    assert "showing lines 5-5 of 6" in window.text


def test_errors_are_clear_messages_not_exceptions(toolset):
    missing = toolset.call("read_file", {"path": "nope.py"})
    assert missing.is_error
    assert "nope.py" in missing.text
    assert toolset.call("read_file", {}).text == "read_file: missing required argument 'path'"
    assert "unknown argument" in toolset.call("read_file", {"path": "a", "x": 1}).text
    assert (
        "must be of type integer"
        in toolset.call("read_file", {"path": "a", "start_line": "1"}).text
    )
    assert "Unknown tool" in toolset.call("rm_rf", {}).text


def test_path_escapes_are_refused(toolset, tmp_path):
    for bad in ("../outside.txt", "/etc/passwd", "tests/../../x.py"):
        for tool, args in (
            ("read_file", {"path": bad}),
            ("list_dir", {"path": bad}),
            ("write_file", {"path": bad, "content": "x"}),
            ("search", {"pattern": "x", "path": bad}),
            ("run_tests", {"path": bad}),
        ):
            result = toolset.call(tool, args)
            assert result.is_error, (tool, bad)
    assert not (tmp_path / "outside.txt").exists()


def test_list_dir(toolset):
    assert toolset.call("list_dir", {}).text.splitlines() == ["src/", "tests/"]
    assert toolset.call("list_dir", {"path": "tests"}).text == "test_ok.py"
    assert toolset.call("list_dir", {"path": "missing"}).is_error


def test_search_falls_back_to_python_when_rg_is_missing(toolset):
    res = toolset.call("search", {"pattern": r"def \w+\(", "path": "src", "glob": "*.py"})
    assert not res.is_error
    assert "src/widgets/parser.py:1:def parse(raw):" in res.text
    assert "src/widgets/parser.py:5:def other():" in res.text
    assert toolset.call("search", {"pattern": "zzz_nothing"}).text == "No matches."
    assert toolset.call("search", {"pattern": "("}).is_error  # invalid regex
    assert (
        "src/widgets/parser.py:1"
        in toolset.call("search", {"pattern": "DEF PARSE", "ignore_case": True}).text
    )


def test_search_prefers_ripgrep_when_present(sandbox, tmp_path):
    seen = []

    class WithRg(LocalSandbox):
        def exec(self, cmd, *, timeout=120.0):
            if cmd[0] == "rg":
                seen.append(list(cmd))
                return ExecResult(0, stdout="a.py:3:hit\n")
            return super().exec(cmd, timeout=timeout)

    sb = WithRg(sandbox.root)
    with TraceWriter(tmp_path / "run", "r", "i") as trace:
        out = ToolSet(sb, trace, "s").call("search", {"pattern": "-e; rm", "path": "src"})
    assert out.text == "a.py:3:hit"
    assert seen[0][-3:] == ["-e; rm", "--", "src"]  # pattern is an argv item, not shell text
    sb.destroy()


def test_write_restrictions_and_edit(toolset, sandbox):
    refused = toolset.call("write_file", {"path": "src/widgets/parser.py", "content": "x"})
    assert refused.is_error
    assert "Tests only." in refused.text
    assert "split('=')" in sandbox.read_file("src/widgets/parser.py")  # untouched
    assert toolset.call("write_file", {"path": "tests/conftest.py", "content": ""}).is_error

    ok = toolset.call("write_file", {"path": "tests/test_new.py", "content": "a = 1\na = 1\n"})
    assert not ok.is_error
    assert toolset.written["tests/test_new.py"] == "a = 1\na = 1\n"
    ambiguous = toolset.call(
        "edit_file", {"path": "tests/test_new.py", "old_string": "a = 1", "new_string": "a = 2"}
    )
    assert ambiguous.is_error
    assert "2 times" in ambiguous.text
    toolset.call(
        "edit_file",
        {
            "path": "tests/test_new.py",
            "old_string": "a = 1",
            "new_string": "a = 2",
            "replace_all": True,
        },
    )
    assert sandbox.read_file("tests/test_new.py") == "a = 2\na = 2\n"
    assert toolset.written["tests/test_new.py"] == "a = 2\na = 2\n"
    assert toolset.call(
        "edit_file", {"path": "tests/test_new.py", "old_string": "zzz", "new_string": "y"}
    ).is_error
    assert toolset.call(
        "edit_file", {"path": "src/widgets/parser.py", "old_string": "raw", "new_string": "y"}
    ).is_error


def test_run_tests_reports_exit_code_and_output(toolset):
    toolset.call(
        "write_file",
        {
            "path": "tests/test_bug.py",
            "content": "from widgets.parser import parse\n\n"
            "def test_bug():\n    assert parse('a=b=c') == ['a', 'b=c']\n",
        },
    )
    failing = toolset.call("run_tests", {"path": "tests/test_bug.py"})
    assert failing.text.startswith("exit code 1")
    assert "assert ['a', 'b', 'c'] == ['a', 'b=c']" in failing.text
    assert toolset.last_test_run.exit_code == 1
    passing = toolset.call("run_tests", {"path": "tests/test_ok.py::test_ok"})
    assert passing.text.startswith("exit code 0")
    assert toolset.call("run_tests", {"keyword": "ok"}).text.startswith("exit code 0")


def test_run_tests_timeout(sandbox, tmp_path):
    sandbox.write_file(
        "tests/test_slow.py", "import time\n\ndef test_slow():\n    time.sleep(30)\n"
    )
    with TraceWriter(tmp_path / "run", "r", "i") as trace:
        res = ToolSet(sandbox, trace, "s", test_timeout=1).call(
            "run_tests", {"path": "tests/test_slow.py"}
        )
    assert res.text.startswith("TIMED OUT")


def test_output_is_truncated_keeping_head_and_tail():
    text = "H" * 100 + "M" * 1000 + "T" * 100
    out = truncate(text, 200, keep_tail=0.5)
    assert len(out) < 300
    assert out.startswith("H" * 100)
    assert out.endswith("T" * 100)
    assert "truncated" in out
    assert truncate("short", 200) == "short"


def test_every_call_emits_a_tool_call_event(sandbox, tmp_path):
    with TraceWriter(tmp_path / "run", "r1", "iss") as trace:
        ts = ToolSet(sandbox, trace, "reproduce", max_output_chars=50)
        ts.call("read_file", {"path": "src/widgets/parser.py"})
        ts.call("read_file", {"path": "nope.py"})
    events = read_trace(tmp_path / "run" / "traces" / "iss.jsonl")
    assert [(e.kind, e.stage, e.tool, e.is_error) for e in events] == [
        ("tool_call", "reproduce", "read_file", False),
        ("tool_call", "reproduce", "read_file", True),
    ]
    assert events[0].args == {"path": "src/widgets/parser.py"}
    assert len(events[0].result) < 150  # truncated in the trace as well
    assert events[0].duration_ms is not None


def test_run_tests_rejects_option_like_paths(toolset):
    assert toolset.call("run_tests", {"path": "--rootdir=/"}).is_error


def test_diff_covers_edits_and_new_files(toolset, sandbox):
    toolset.call(
        "edit_file",
        {"path": "tests/test_ok.py", "old_string": "assert True", "new_string": "assert 1"},
    )
    toolset.call(
        "write_file", {"path": "tests/test_new.py", "content": "def test_n():\n    pass\n"}
    )
    diff = toolset.diff()
    assert "--- a/tests/test_ok.py" in diff and "--- /dev/null" in diff
    sandbox.write_file("tests/test_ok.py", "def test_ok():\n    assert True\n")  # undo
    (sandbox.root / "tests" / "test_new.py").unlink()
    sandbox.apply_patch(diff)
    assert "assert 1" in sandbox.read_file("tests/test_ok.py")
    assert toolset.originals["tests/test_new.py"] is None


def test_observer_sees_writes_and_may_raise(sandbox, tmp_path):
    seen = []

    def observer(name, args, result, writes):
        seen.append((name, [w.path for w in writes]))
        if name == "run_tests":
            raise RuntimeError("stop")

    with TraceWriter(tmp_path / "run", "r", "i") as trace:
        ts = ToolSet(sandbox, trace, "fix", observer=observer)
        ts.call("write_file", {"path": "src/widgets/x.py", "content": "x = 1\n"})
        with pytest.raises(RuntimeError):
            ts.call("run_tests", {"path": "tests/test_ok.py"})
    assert seen[0] == ("write_file", ["src/widgets/x.py"])


class FlakySandbox:
    """Delegates to a real sandbox but fails the first N exec calls like a flaky docker CLI."""

    def __init__(self, inner, failures):
        self.inner, self.failures = inner, failures
        self.pytest_command = inner.pytest_command

    def exec(self, cmd, *, timeout=120.0):
        if cmd[0] != "test" and self.failures:
            self.failures -= 1
            from patchwork.sandbox import SandboxError

            raise SandboxError("docker exec failed")
        return self.inner.exec(cmd, timeout=timeout)

    def __getattr__(self, name):
        return getattr(self.inner, name)


def test_transient_sandbox_failures_are_retried_with_backoff(sandbox, tmp_path):
    delays = []
    with TraceWriter(tmp_path / "run", "r", "i") as trace:
        ts = ToolSet(FlakySandbox(sandbox, 2), trace, "fix", sleep=delays.append, retry_delay=0.1)
        out = ts.call("run_tests", {"path": "tests/test_ok.py"})
    assert not out.is_error and "exit code 0" in out.text
    assert delays == [0.1, 0.2]
    events = read_trace(tmp_path / "run" / "traces" / "i.jsonl")
    assert events[-1].retries == 2


def test_persistent_sandbox_failure_is_reported_to_the_model(sandbox, tmp_path):
    with TraceWriter(tmp_path / "run", "r", "i") as trace:
        ts = ToolSet(FlakySandbox(sandbox, 99), trace, "fix", sleep=lambda _: None)
        out = ts.call("run_tests", {})
    assert out.is_error and "not caused by your arguments" in out.text


def test_enum_arguments_are_validated():
    from patchwork.stages.terminal import FIX_REASONS, handle_escalate

    reply, said = handle_escalate({"reason": "bored", "summary": "x"}, FIX_REASONS)
    assert said is None and "must be one of" in reply
    reply, said = handle_escalate({"reason": "cannot_fix", "summary": " why "}, FIX_REASONS)
    assert said == ("cannot_fix", "why")
