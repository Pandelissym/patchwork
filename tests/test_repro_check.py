import json
import subprocess

import pytest

from patchwork.eval import AgentSolver, ReproCheck, check_reproduction, run_eval
from patchwork.eval.baselines import BaselineSolver
from patchwork.llm import FakeLLM, LLMResponse, ToolCall, Usage
from patchwork.repo import RepoCache
from patchwork.sandbox import LocalSandboxProvider
from patchwork.stages import ReproductionResult
from patchwork.trace import read_trace

GOOD_TEST = (
    "from widgets.parser import parse_option\n\n\n"
    "def test_value_with_equals():\n    assert parse_option('a=b=c') == ['a', 'b=c']\n"
)
PROVIDER = LocalSandboxProvider({"PYTHONPATH": "src"})


@pytest.fixture
def world(local_remote, make_issue, tmp_path):
    """(issue, snapshot) where the issue's fix_patch is the real source-only fix diff."""
    root, base, fix = local_remote
    patch = subprocess.run(
        ["git", "diff", base, fix, "--", "src"],
        cwd=root / "acme" / "widgets",
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    issue = make_issue(1, base, fix, fix_patch=patch, split="dev")
    cache = RepoCache(tmp_path / "cache", remote_template=str(root / "{repo}"))
    return issue, cache, cache.export("acme/widgets", base)


def repro(content: str, path: str = "tests/test_repro.py") -> ReproductionResult:
    return ReproductionResult(
        status="submitted",
        test_path=path,
        files={path: content},
        pre_fix_outcome="failed",
    )


def check(world, result, **kwargs) -> ReproCheck:
    issue, _, snapshot = world
    return check_reproduction(result, issue, snapshot, PROVIDER, **kwargs)


def test_valid_when_it_fails_before_and_passes_after_the_fix(world):
    result = check(world, repro(GOOD_TEST))
    assert result.valid
    assert result.reason == "valid"
    assert (result.base_outcome, result.fixed_outcome) == ("failed", "passed")
    assert "b=c" in result.base_output


def test_invalid_when_it_already_passes_on_the_base_commit(world):
    result = check(world, repro("def test_trivial():\n    assert True\n"))
    assert not result.valid
    assert result.base_outcome == "passed"
    assert result.fixed_outcome == "not_run"
    assert "does not fail on the base commit" in result.reason


def test_invalid_when_it_still_fails_after_the_real_fix(world):
    wrong = (
        "from widgets.parser import parse_option\n\n\n"
        "def test_wrong_expectation():\n    assert parse_option('a=b') == ['nope']\n"
    )
    result = check(world, repro(wrong))
    assert not result.valid
    assert (result.base_outcome, result.fixed_outcome) == ("failed", "failed")
    assert "does not pass with the real fix" in result.reason


def test_import_errors_are_not_a_failing_reproduction(world):
    result = check(world, repro("from widgets.nothing import x\n\n\ndef test_x():\n    x()\n"))
    assert not result.valid
    assert result.base_outcome == "error"


def test_unusable_inputs_are_invalid_not_crashes(world):
    issue, _, snapshot = world
    assert not check(world, ReproductionResult(status="no_submission")).valid
    smuggled = ReproductionResult(
        status="submitted",
        test_path="tests/test_repro.py",
        files={"tests/test_repro.py": GOOD_TEST, "src/widgets/parser.py": "x = 1"},
    )
    result = check(world, smuggled)
    assert not result.valid
    assert "not tests" in result.reason
    broken = issue.model_copy(update={"fix_patch": "--- a/x\n+++ b/x\n@@ -1 +1 @@\n-a\n+b\n"})
    patch_fail = check_reproduction(repro(GOOD_TEST), broken, snapshot, PROVIDER)
    assert not patch_fail.valid
    assert "fix_patch did not apply" in patch_fail.reason
    empty = issue.model_copy(update={"fix_patch": ""})
    assert "no fix_patch" in check_reproduction(repro(GOOD_TEST), empty, snapshot, PROVIDER).reason


def test_check_does_not_modify_the_shared_snapshot(world):
    _, _, snapshot = world
    check(world, repro(GOOD_TEST))
    assert not (snapshot / "tests" / "test_repro.py").exists()
    assert "split('=')" in (snapshot / "src/widgets/parser.py").read_text()


# --- wired into the runner ------------------------------------------------------------------------


def tool(name, call_id, **arguments):
    return LLMResponse(
        model="m",
        tool_calls=[ToolCall(id=call_id, name=name, arguments=arguments)],
        usage=Usage(tokens_in=1000, tokens_out=100, cost_usd=0.02),
    )


def script():
    return [
        tool("write_file", "1", path="tests/test_repro.py", content=GOOD_TEST),
        tool("submit_reproduction", "2", test_path="tests/test_repro.py", summary="splits on ="),
    ]


def test_runner_records_reproduction_and_valid_rate(world, tmp_path):
    issue, cache, _ = world
    second = issue.model_copy(update={"id": "acme__widgets-2", "number": 2})
    llm = FakeLLM(script())  # the second issue gets no responses: its stage errors out
    solver = AgentSolver(llm, model="m")

    run_dir = run_eval(
        [issue, second],
        solver,
        cache,
        tmp_path / "runs",
        split="dev",
        sandboxes=PROVIDER,
        extra_config={"model": "m"},
        run_id="r1",
    )

    results = json.loads((run_dir / "results.json").read_text())
    rows = {r["id"]: r for r in results["issues"]}
    ok, failed = rows["acme__widgets-1"], rows["acme__widgets-2"]
    assert ok["repro_check"]["valid"] is True
    assert ok["reproduction"]["status"] == "submitted"
    assert ok["reproduction"]["files"] == {"tests/test_repro.py": GOOD_TEST}
    assert ok["cost_usd"] == pytest.approx(0.04)
    assert ok["errors"] == {}
    assert ok["hits"]["@1"] is True  # localization still runs for the agent solver
    # A failing stage is recorded in its row and the run carries on.
    assert "reproduce" in failed["errors"]
    assert failed["repro_check"] is None
    assert failed["reproduce_attempted"] is True
    metrics = results["metrics"]["reproduce"]
    assert metrics["valid_repro_rate"] == 0.5
    assert (metrics["n_attempted"], metrics["n_valid"], metrics["n_stage_errors"]) == (2, 1, 1)
    assert results["metrics"]["cost"]["usd_total"] == pytest.approx(0.04)
    assert results["config"]["model"] == "m"
    summary = (run_dir / "summary.md").read_text()
    assert "Valid reproduction rate | 50.0% | 2" in summary
    assert "| valid |" in summary
    assert "reproduce: RuntimeError" in summary

    # Ground truth never reaches the model, and the trace has every stage.
    sent = json.dumps([[m.content for m in r["messages"]] for r in llm.requests])
    assert "split('=', 1)" not in sent
    assert issue.fix_patch.splitlines()[0] not in sent
    events = read_trace(run_dir / "traces" / "acme__widgets-1.jsonl")
    stages = [(e.stage, e.kind) for e in events if e.kind in ("stage_start", "result")]
    assert stages == [
        ("localize", "stage_start"),
        ("localize", "result"),
        ("reproduce", "stage_start"),
        ("reproduce", "result"),
        ("repro_check", "stage_start"),
        ("repro_check", "result"),
    ]
    assert any(e.kind == "llm_call" and e.cost_usd == 0.02 for e in events)


def test_baseline_solver_skips_reproduction(world, tmp_path):
    issue, cache, _ = world
    run_dir = run_eval(
        [issue], BaselineSolver(), cache, tmp_path / "runs", split="dev", sandboxes=PROVIDER
    )
    results = json.loads((run_dir / "results.json").read_text())
    assert results["metrics"]["reproduce"]["valid_repro_rate"] is None
    assert results["issues"][0]["reproduce_attempted"] is False
    assert "Valid reproduction rate" not in (run_dir / "summary.md").read_text()


def test_repro_check_failure_is_recorded(world, tmp_path, monkeypatch):
    issue, cache, _ = world

    def boom(*args, **kwargs):
        raise RuntimeError("sandbox exploded")

    monkeypatch.setattr("patchwork.eval.runner.check_reproduction", boom)
    run_dir = run_eval(
        [issue],
        AgentSolver(FakeLLM(script()), model="m"),
        cache,
        tmp_path / "runs",
        split="dev",
        sandboxes=PROVIDER,
    )
    row = json.loads((run_dir / "results.json").read_text())["issues"][0]
    assert row["errors"] == {"repro_check": "RuntimeError: sandbox exploded"}
    assert row["reproduction"]["status"] == "submitted"
