import pytest

from patchwork.budget import Budget
from patchwork.eval.solver import Task
from patchwork.guard import Guard
from patchwork.llm import FakeLLM
from patchwork.loops import LoopDetector
from patchwork.orchestrate import OrchestratorConfig, solve_fsm, solve_loop
from patchwork.repo import RepoCache
from patchwork.sandbox import LocalSandbox
from patchwork.trace import TraceWriter, read_trace
from tests.helpers import BAD_EDIT, FIXED_PARSER, GOOD_EDIT, REPRO_TEST, call, reply

ENV = {"PYTHONPATH": "src"}


@pytest.fixture
def task(make_issue, local_remote):
    _, base, fix_sha = local_remote
    return Task.from_issue(make_issue(1, base, fix_sha))


@pytest.fixture
def snapshot(local_remote, tmp_path):
    root, base, _ = local_remote
    return RepoCache(tmp_path / "cache", remote_template=str(root / "{repo}")).export(
        "acme/widgets", base
    )


def run(orchestrator, task, snapshot, tmp_path, responses, *, mode="reproduce_first", budget=None,
        guard=None, **cfg):  # fmt: skip
    llm = FakeLLM(responses)
    budget = budget or Budget()
    config = OrchestratorConfig(model="m", mode=mode, **cfg)
    with (
        TraceWriter(tmp_path / "run", "r", task.id) as trace,
        LocalSandbox(snapshot, extra_env=ENV) as sandbox,
    ):
        outcome = orchestrator(
            task,
            sandbox,
            lambda: LocalSandbox(snapshot, extra_env=ENV),
            llm,
            trace,
            budget,
            config,
            guard,
        )
    events = read_trace(tmp_path / "run" / "traces" / f"{task.id}.jsonl")
    return outcome, llm, budget, events


WRITE_TEST = call("write_file", "w", path="tests/test_repro.py", content=REPRO_TEST)
SUBMIT_REPRO = call("submit_reproduction", "s", test_path="tests/test_repro.py", summary="s")
FSM_HAPPY = [
    reply(WRITE_TEST),
    reply(SUBMIT_REPRO),
    reply(call("edit_file", "e", **GOOD_EDIT)),
    reply(call("submit_patch", "p", summary="split once")),
]


def stages(events):
    return [(e.stage, e.kind) for e in events if e.kind in ("stage_start", "escalation")]


def test_fsm_happy_path_runs_every_state_in_order(task, snapshot, tmp_path):
    outcome, _, budget, events = run(solve_fsm, task, snapshot, tmp_path, FSM_HAPPY)
    assert outcome.kind == "patch" and outcome.escalation is None
    assert outcome.orchestrator == "fsm" and outcome.mode == "reproduce_first"
    assert outcome.patch.test_path == "tests/test_repro.py"
    assert "raw.split('=', 1)" in outcome.patch.diff
    assert outcome.reproduction.status == "submitted"
    assert [s for s, k in stages(events)] == ["reproduce", "fix", "verify", "report"]
    assert budget.steps == 4 and budget.usage.cost_usd == pytest.approx(0.04)


def test_fsm_gives_up_after_three_reproduction_attempts(task, snapshot, tmp_path):
    chatter = [reply(text="I cannot write a test.") for _ in range(3)]
    outcome, llm, _, events = run(solve_fsm, task, snapshot, tmp_path, chatter)
    assert outcome.kind == "escalation" and outcome.escalation.reason == "no_valid_reproduction"
    assert "3 attempts" in outcome.escalation.summary
    assert [s for s, k in stages(events)].count("reproduce") == 3
    assert stages(events)[-1] == ("escalate", "escalation")
    # later attempts are told what happened before
    assert "Attempt 1" in str(llm.requests[1]["messages"][1].content)
    assert any("reproduction attempt 1" in a for a in outcome.escalation.evidence.attempts)


def test_failed_reproduction_attempts_do_not_leave_files_behind(task, snapshot, tmp_path):
    passing = "def test_nothing():\n    assert True\n"
    attempt1 = [
        reply(call("write_file", "w", path="tests/test_a.py", content=passing)),
        reply(text="done"),
    ]
    outcome, _, _, _ = run(
        solve_fsm, task, snapshot, tmp_path, [*attempt1, *FSM_HAPPY], max_repro_attempts=2
    )
    assert outcome.kind == "patch"
    assert set(outcome.patch.test_files) == {"tests/test_repro.py"}


def test_fsm_declared_ambiguity_is_an_escalation(task, snapshot, tmp_path):
    outcome, _, _, _ = run(
        solve_fsm,
        task,
        snapshot,
        tmp_path,
        [reply(call("escalate", "e", reason="ambiguous_issue", summary="what is expected?"))],
    )
    assert outcome.escalation.reason == "ambiguous_issue"
    assert "what is expected?" in outcome.escalation.summary


def test_budget_exhaustion_mid_fix_is_an_escalation_with_evidence(task, snapshot, tmp_path):
    responses = [*FSM_HAPPY[:3], reply(call("run_tests", "t"))]
    outcome, _, budget, _ = run(
        solve_fsm, task, snapshot, tmp_path, responses, budget=Budget(max_steps=4)
    )
    esc = outcome.escalation
    assert esc.reason == "budget_exhausted" and "steps" in esc.summary
    assert "raw.split('=', 1)" in esc.evidence.partial_patch
    assert esc.evidence.cost["steps"] == 4
    assert any(a.startswith("edit_file") for a in esc.evidence.attempts)
    assert budget.exceeded().kind == "steps"


def test_budget_exhausted_during_reproduction_stops_the_whole_run(task, snapshot, tmp_path):
    outcome, llm, _, _ = run(
        solve_fsm,
        task,
        snapshot,
        tmp_path,
        [reply(call("list_dir", "1"), cost=3.0), reply(call("list_dir", "2"))],
        budget=Budget(max_cost_usd=2.0),
    )
    assert outcome.escalation.reason == "budget_exhausted"
    assert len(llm.requests) == 1  # no further attempts once the money is gone


def test_loop_detection_escalates(task, snapshot, tmp_path):
    reads = [reply(call("read_file", f"r{n}", path="src/widgets/parser.py")) for n in range(6)]
    outcome, _, _, _ = run(
        solve_fsm, task, snapshot, tmp_path, [*FSM_HAPPY[:2], *reads],
        guard=Guard(LoopDetector(max_repeat=3)),
    )  # fmt: skip
    assert outcome.escalation.reason == "loop_detected"


def test_fix_that_breaks_existing_tests_escalates_with_the_regression(task, snapshot, tmp_path):
    submits = [reply(call("submit_patch", f"p{n}", summary=f"try {n}")) for n in range(3)]
    outcome, _, _, _ = run(
        solve_fsm,
        task,
        snapshot,
        tmp_path,
        [*FSM_HAPPY[:2], reply(call("edit_file", "e", **BAD_EDIT)), *submits],
    )
    esc = outcome.escalation
    assert esc.reason == "breaks_existing_tests" and "test_plain_pair" in esc.summary
    assert "'a', 'b=c'" in esc.evidence.partial_patch
    assert "test_plain_pair" in esc.evidence.last_test_output


def test_model_can_give_up_honestly_in_the_fix_stage(task, snapshot, tmp_path):
    outcome, _, _, _ = run(
        solve_fsm,
        task,
        snapshot,
        tmp_path,
        [*FSM_HAPPY[:2], reply(call("escalate", "g", reason="cannot_fix", summary="too deep"))],
    )
    assert outcome.escalation.reason == "fix_failed" and "too deep" in outcome.escalation.summary


def test_an_unexpected_error_becomes_a_stage_error_escalation(task, snapshot, tmp_path):
    # FakeLLM raises RuntimeError when its script runs out: a stand-in for any crash.
    outcome, _, _, events = run(solve_fsm, task, snapshot, tmp_path, FSM_HAPPY[:2])
    assert outcome.kind == "escalation" and outcome.escalation.reason == "stage_error"
    assert "ran out of scripted responses" in outcome.escalation.summary
    assert any(e.kind == "error" and e.stage == "fix" for e in events)


def test_fix_directly_skips_reproduction(task, snapshot, tmp_path):
    responses = [FSM_HAPPY[2], FSM_HAPPY[3]]
    outcome, _, _, events = run(solve_fsm, task, snapshot, tmp_path, responses, mode="fix_directly")
    assert outcome.kind == "patch" and outcome.mode == "fix_directly"
    assert outcome.patch.test_path is None and outcome.reproduction is None
    assert "reproduce" not in [s for s, _ in stages(events)]


def test_loop_orchestrator_happy_path(task, snapshot, tmp_path):
    responses = [
        reply(call("search", "1", pattern="parse_option")),
        reply(WRITE_TEST),
        reply(call("edit_file", "e", **GOOD_EDIT)),
        reply(call("submit_patch", "p", summary="split once", test_path="tests/test_repro.py")),
    ]
    outcome, llm, _, events = run(solve_loop, task, snapshot, tmp_path, responses)
    assert outcome.kind == "patch" and outcome.orchestrator == "loop"
    assert outcome.patch.test_path == "tests/test_repro.py"
    assert outcome.reproduction.test_path == "tests/test_repro.py"
    tools = {t["name"] for t in llm.requests[0]["tools"]}
    assert tools >= {"read_file", "write_file", "run_tests", "submit_patch", "escalate"}
    assert "submit_reproduction" not in tools
    assert [s for s, k in stages(events)] == ["agent", "verify", "report"]


def test_loop_rejects_a_test_that_does_not_fail_without_the_fix(task, snapshot, tmp_path):
    useless = "def test_nothing():\n    assert True\n"
    responses = [
        reply(call("write_file", "1", path="tests/test_x.py", content=useless)),
        reply(call("edit_file", "2", **GOOD_EDIT)),
        *[reply(call("submit_patch", f"s{n}", summary=f"try {n}", test_path="tests/test_x.py"))
          for n in range(3)],
    ]  # fmt: skip
    outcome, _, _, _ = run(solve_loop, task, snapshot, tmp_path, responses)
    assert outcome.escalation.reason == "no_valid_reproduction"


def test_loop_fix_directly_needs_no_test(task, snapshot, tmp_path):
    responses = [
        reply(call("write_file", "1", path="src/widgets/parser.py", content=FIXED_PARSER)),
        reply(call("submit_patch", "2", summary="s")),
    ]
    outcome, _, _, _ = run(solve_loop, task, snapshot, tmp_path, responses, mode="fix_directly")
    assert outcome.kind == "patch" and outcome.mode == "fix_directly"
    assert outcome.reproduction is None


def test_loop_budget_and_error_handling_match_the_fsm(task, snapshot, tmp_path):
    outcome, _, _, _ = run(
        solve_loop,
        task,
        snapshot,
        tmp_path,
        [reply(call("list_dir", "1")), reply(call("list_dir", "2", path="src"))],
        budget=Budget(max_steps=2),
    )
    assert outcome.escalation.reason == "budget_exhausted"
    crashed, _, _, _ = run(solve_loop, task, snapshot, tmp_path, [])
    assert crashed.escalation.reason == "stage_error"


def test_outcome_must_be_exactly_a_patch_or_an_escalation():
    from pydantic import ValidationError

    from patchwork.escalation import Escalation, Outcome, Patch

    with pytest.raises(ValidationError):
        Outcome(kind="patch")
    with pytest.raises(ValidationError):
        Outcome(
            kind="patch",
            patch=Patch(diff="x"),
            escalation=Escalation(reason="stage_error", summary="s"),
        )
    Outcome(kind="escalation", escalation=Escalation(reason="stage_error", summary="s"))
