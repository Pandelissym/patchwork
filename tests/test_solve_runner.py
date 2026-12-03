import json

import pytest

from patchwork.eval import FsmSolver, LoopSolver, run_eval
from patchwork.eval.runner import aggregate, outcome_label
from patchwork.llm import FakeLLM
from patchwork.repo import RepoCache
from patchwork.sandbox import LocalSandboxProvider
from patchwork.trace import read_trace
from tests.helpers import BAD_EDIT, GOOD_EDIT, REPRO_TEST, call, reply

HAPPY = [
    reply(call("write_file", "w", path="tests/test_repro.py", content=REPRO_TEST)),
    reply(call("submit_reproduction", "s", test_path="tests/test_repro.py", summary="s")),
    reply(call("edit_file", "e", **GOOD_EDIT)),
    reply(call("submit_patch", "p", summary="split once")),
]


@pytest.fixture
def env(local_remote, real_issue, tmp_path):
    root, _, _ = local_remote
    cache = RepoCache(tmp_path / "cache", remote_template=str(root / "{repo}"))
    return cache, LocalSandboxProvider({"PYTHONPATH": "src"}), tmp_path / "runs"


def run(solver, issues, env, **kwargs):
    cache, provider, runs = env
    run_dir = run_eval(
        issues, solver, cache, runs, split="dev", sandboxes=provider, run_id="r", **kwargs
    )
    return run_dir, json.loads((run_dir / "results.json").read_text())


def test_fsm_run_records_patch_resolution_and_metrics(real_issue, env):
    solver = FsmSolver(FakeLLM(HAPPY), model="m")
    run_dir, results = run(solver, [real_issue()], env)
    row = results["issues"][0]
    assert row["solved"] and row["outcome"]["kind"] == "patch"
    assert row["resolution"]["resolved"] and row["errors"] == {}
    assert row["steps"] == 4 and row["cost_usd"] == pytest.approx(0.04) and row["solve_s"] >= 0
    assert row["repro_check"]["valid"] is True
    m = results["metrics"]
    assert m["fix"]["resolution_rate"] == 1.0 and m["fix"]["n_resolved"] == 1
    assert m["fix"]["patch_precision"] == 1.0
    assert m["escalate"]["escalation_rate"] == 0.0
    assert m["escalate"]["escalation_precision"] is None  # no escalations to judge
    assert m["reproduce"]["valid_repro_rate"] == 1.0
    assert m["cost"]["usd_per_resolved"] == pytest.approx(0.04)
    summary = (run_dir / "summary.md").read_text()
    assert "| Fix | Resolution rate | 100.0% | 1 |" in summary
    assert "| resolved |" in summary
    events = read_trace(run_dir / "traces" / "acme__widgets-1.jsonl")
    kinds = [(e.stage, e.kind) for e in events if e.kind in ("result", "stage_start")]
    assert ("evaluate", "result") in kinds and ("solve", "stage_start") in kinds


def test_unwarranted_escalation_counts_against_precision(real_issue, env):
    # The model finds the real fix, then gives up before submitting: an imprecise escalation.
    script = [
        *HAPPY[:3],
        reply(call("escalate", "g", reason="cannot_fix", summary="not sure it is right")),
    ]
    _, results = run(FsmSolver(FakeLLM(script), model="m"), [real_issue()], env)
    row = results["issues"][0]
    assert row["outcome"]["kind"] == "escalation"
    assert row["outcome"]["escalation"]["evidence"]["partial_patch"]
    assert row["resolution"]["resolved"] is True  # the partial patch would have resolved it
    assert "imprecise" in outcome_label(row)
    m = results["metrics"]
    assert m["fix"]["resolution_rate"] == 0.0
    assert m["escalate"]["escalation_rate"] == 1.0
    assert m["escalate"]["escalation_precision"] == 0.0
    assert m["escalate"]["by_reason"] == {"fix_failed": 1}


def test_warranted_escalation_is_precise(real_issue, env):
    script = [*HAPPY[:2], reply(call("escalate", "g", reason="cannot_fix", summary="no idea"))]
    _, results = run(FsmSolver(FakeLLM(script), model="m"), [real_issue()], env)
    assert results["metrics"]["escalate"]["escalation_precision"] == 1.0
    assert "precise" in outcome_label(results["issues"][0])


def test_a_regressing_patch_is_a_patch_but_not_resolved(real_issue, env):
    # An agent that never runs the suite cannot be stopped by it here, so use direct mode and
    # a verifier-friendly script: the submission is rejected, so the run escalates instead.
    script = [
        reply(call("edit_file", "e", **BAD_EDIT)),
        *[reply(call("submit_patch", f"p{n}", summary=f"try {n}")) for n in range(3)],
    ]
    solver = FsmSolver(FakeLLM(script), model="m", mode="fix_directly")
    _, results = run(solver, [real_issue()], env)
    row = results["issues"][0]
    assert row["outcome"]["escalation"]["reason"] == "breaks_existing_tests"
    assert row["resolution"]["resolved"] is False  # and indeed the partial patch is no good


def test_loop_solver_runs_through_the_same_runner(real_issue, env):
    script = [
        reply(call("write_file", "w", path="tests/test_repro.py", content=REPRO_TEST)),
        reply(call("edit_file", "e", **GOOD_EDIT)),
        reply(call("submit_patch", "p", summary="s", test_path="tests/test_repro.py")),
    ]
    _, results = run(LoopSolver(FakeLLM(script), model="m"), [real_issue()], env)
    assert results["config"]["solver"] == "agent-loop"
    assert results["issues"][0]["resolution"]["resolved"] is True
    assert results["issues"][0]["repro_check"]["valid"] is True


def test_a_crashing_solver_is_recorded_as_an_escalation_and_the_run_continues(real_issue, env):
    class Crashy(FsmSolver):
        def solve(self, task, sandbox, fresh, ctx, budget):
            if task.number == 1:
                raise ValueError("boom")
            return super().solve(task, sandbox, fresh, ctx, budget)

    solver = Crashy(FakeLLM(HAPPY), model="m")
    _, results = run(solver, [real_issue(1), real_issue(2)], env)
    rows = {r["id"]: r for r in results["issues"]}
    crashed = rows["acme__widgets-1"]
    assert crashed["errors"]["solve"] == "ValueError: boom"
    assert crashed["outcome"]["kind"] == "escalation"
    assert crashed["outcome"]["escalation"]["reason"] == "stage_error"
    assert rows["acme__widgets-2"]["outcome"]["kind"] == "patch"  # the next issue still ran
    for r in results["issues"]:  # exactly one of the two, always
        assert (r["outcome"]["patch"] is None) != (r["outcome"]["escalation"] is None)


def test_unevaluable_issues_are_excluded_from_rates_not_counted_as_failures(real_issue, env):
    issues = [real_issue(1), real_issue(2, test_patch="")]
    solver = FsmSolver(FakeLLM([*HAPPY, *HAPPY]), model="m")
    _, results = run(solver, issues, env)
    fix = results["metrics"]["fix"]
    assert fix["n_attempted"] == 2 and fix["n_unevaluable"] == 1
    assert fix["resolution_rate"] == 1.0  # 1 resolved of the 1 issue the evaluator could judge


def test_aggregate_without_solves_keeps_the_schema_stable():
    m = aggregate([])
    assert m["fix"]["resolution_rate"] is None
    assert m["escalate"]["escalation_precision"] is None
    assert m["cost"]["usd_per_resolved"] is None


def test_stage_errors_do_not_count_toward_escalation_precision(real_issue, env):
    class Crashy(FsmSolver):
        def solve(self, task, sandbox, fresh, ctx, budget):
            raise ValueError("boom")

    _, results = run(Crashy(FakeLLM([]), model="m"), [real_issue()], env)
    esc = results["metrics"]["escalate"]
    assert esc["n_escalations"] == 1 and esc["escalation_precision"] is None
    assert esc["n_unevaluable"] == 1


def test_large_partial_patches_are_kept_whole():
    from patchwork.escalation import Journal

    big = "+x\n" * 20_000
    assert Journal().evidence(partial_patch=big, cost={}).partial_patch == big


def test_resume_skips_finished_issues_and_spending_stop_is_recorded(real_issue, env):
    cache, provider, runs = env
    issues = [real_issue(1), real_issue(2)]
    llm = FakeLLM(HAPPY)
    solver = FsmSolver(llm, model="m")
    calls = []

    def stop_after_one():
        calls.append(1)
        return "spending cap" if len(calls) > 1 else None

    run_dir = run_eval(
        issues, solver, cache, runs, split="dev", sandboxes=provider, run_id="x",
        stop_reason=stop_after_one,
    )  # fmt: skip
    first = json.loads((run_dir / "results.json").read_text())
    assert first["complete"] is False and len(first["issues"]) == 1
    assert first["config"]["stopped"] == {"reason": "spending cap", "completed": 1, "planned": 2}
    assert "STOPPED EARLY (spending cap)" in (run_dir / "summary.md").read_text()

    # Resume: only the missing issue runs, so only one more scripted conversation is consumed.
    solver2 = FsmSolver(FakeLLM(HAPPY), model="m")
    run_eval(issues, solver2, cache, runs, split="dev", sandboxes=provider, run_id="x", resume=True)
    final = json.loads((run_dir / "results.json").read_text())
    assert final["complete"] is True and final["config"]["stopped"] is None
    assert [r["id"] for r in final["issues"]] == [i.id for i in issues]
    assert len(solver2.llm.requests) == 4  # one issue's worth of calls, not two


def test_resume_drops_a_torn_row_and_reruns_that_issue(real_issue, env):
    cache, provider, runs = env
    issue = real_issue(1)
    run_dir = run_eval(
        [issue], FsmSolver(FakeLLM(HAPPY), model="m"), cache, runs,
        split="dev", sandboxes=provider, run_id="t",
    )  # fmt: skip
    rows = run_dir / "rows.jsonl"
    rows.write_text(rows.read_text()[:-40])  # killed mid-write
    stale = run_dir / "traces" / f"{issue.id}.jsonl"
    assert stale.exists()
    run_eval(
        [issue], FsmSolver(FakeLLM(HAPPY), model="m"), cache, runs,
        split="dev", sandboxes=provider, run_id="t", resume=True,
    )  # fmt: skip
    final = json.loads((run_dir / "results.json").read_text())
    assert len(final["issues"]) == 1 and final["issues"][0]["resolution"]["resolved"]
    events = [json.loads(line) for line in stale.read_text().splitlines()]
    assert sum(e["stage"] == "solve" and e["kind"] == "stage_start" for e in events) == 1


def test_reproduce_stage_can_be_routed_to_another_model(real_issue, env):
    from patchwork.llm import RoutingLLM

    fake = FakeLLM(HAPPY)
    llm = RoutingLLM(fake, {"cheap": "haiku", "strong": "sonnet"})
    solver = FsmSolver(llm, model="strong", reproduce_model="cheap")
    run(solver, [real_issue()], env)
    assert [r["model"] for r in fake.requests] == ["haiku", "haiku", "sonnet", "sonnet"]
    assert set(llm.by_model) == {"haiku", "sonnet"}


def test_fix_directly_with_no_routing_uses_one_model(real_issue, env):
    fake = FakeLLM(HAPPY[2:])
    run(
        FsmSolver(fake, model="strong", reproduce_model="cheap", mode="fix_directly"),
        [real_issue()],
        env,
    )
    assert {r["model"] for r in fake.requests} == {"strong"}
