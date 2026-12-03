import json
from datetime import date

import pytest

from patchwork.experiments import (
    ExperimentError,
    build_report,
    load_experiment,
    plan,
    render_plan,
    run_experiment,
)
from patchwork.failures import load_manual_tags
from patchwork.llm import FakeLLM
from patchwork.repo import RepoCache
from patchwork.sandbox import LocalSandboxProvider
from tests.helpers import GOOD_EDIT, REPRO_TEST, call, reply

TOML = """
name = "demo"
question = "Does reproducing first help?"
repeats = 2
[models]
strong = "sonnet"
cheap = "haiku"
[budget]
usd = 0.1
[[arm]]
name = "repro"
solver = "agent-fsm"
model = "strong"
reproduce_model = "cheap"
[[arm]]
name = "direct"
solver = "agent-fsm"
mode = "fix-directly"
model = "strong"
"""
REPRO = [
    reply(call("write_file", "w", path="tests/test_repro.py", content=REPRO_TEST)),
    reply(call("submit_reproduction", "s", test_path="tests/test_repro.py", summary="s")),
    reply(call("edit_file", "e", **GOOD_EDIT)),
    reply(call("submit_patch", "p", summary="split once")),
]
DIRECT = REPRO[2:]


@pytest.fixture
def exp(tmp_path):
    path = tmp_path / "demo.toml"
    path.write_text(TOML)
    return load_experiment(path)


@pytest.fixture
def env(local_remote, tmp_path):
    root, _, _ = local_remote
    cache = RepoCache(tmp_path / "cache", remote_template=str(root / "{repo}"))
    return cache, LocalSandboxProvider({"PYTHONPATH": "src"})


def go(exp, issues, env, tmp_path, script, **kw):
    cache, sandboxes = env
    return run_experiment(
        exp, issues, cache, FakeLLM(script), sandboxes, tmp_path / "out", tmp_path / "llm", **kw
    )


def test_load_validates(tmp_path):
    def load(text):
        p = tmp_path / "x.toml"
        p.write_text(text)
        return load_experiment(p)

    with pytest.raises(ExperimentError, match="at least one"):
        load('name = "x"')
    with pytest.raises(ExperimentError, match="unique"):
        load('[[arm]]\nname="a"\nsolver="agent-fsm"\nmodel="m"\n' * 2)
    with pytest.raises(ExperimentError, match="reproduce_model only applies"):
        load('[[arm]]\nname="a"\nsolver="agent-loop"\nmodel="m"\nreproduce_model="n"')
    with pytest.raises(ExperimentError, match="lowercase"):
        load('[[arm]]\nname="../a"\nsolver="agent-fsm"\nmodel="m"')
    with pytest.raises(ExperimentError, match="Extra inputs"):
        load('typo = 1\n[[arm]]\nname="a"\nsolver="agent-fsm"\nmodel="m"')


def test_config_models_and_plan(exp):
    assert exp.concrete_models() == {"sonnet", "haiku"}
    p = plan(exp, n_issues=10, repeats=2)
    assert p.n_runs == 40 and p.worst_case_usd == pytest.approx(10 * 2 * (0.1 + 0.1))
    text = render_plan(p, spent_usd=1.5, max_total_usd=3)
    assert "10 issues x 2 arms x 2 repeats = 40" in text and "Already billed" in text


def test_shipped_experiment_configs_load():
    from pathlib import Path

    paths = sorted((Path(__file__).parent.parent / "experiments").glob("*.toml"))
    assert {p.stem for p in paths} >= {"orchestration", "model-routing", "reproduce-first"}
    for path in paths:
        e = load_experiment(path)
        assert e.split == "test" and e.repeats == 2 and len(e.arms) >= 2


def test_runs_every_arm_and_repeat_and_reports(real_issue, exp, env, tmp_path):
    script = [*REPRO, *DIRECT, *REPRO, *DIRECT]  # rep 0: repro, direct; rep 1: repro, direct
    result = go(exp, [real_issue(1)], env, tmp_path, script)
    out = tmp_path / "out" / "demo"
    assert result.ran == ["repro-0", "direct-0", "repro-1", "direct-1"] and not result.stopped
    for run in result.ran:
        data = json.loads((out / run / "results.json").read_text())
        assert data["complete"] and data["issues"][0]["resolution"]["resolved"]
    assert json.loads((out / "spend.json").read_text())["usd"] == pytest.approx(0.04 * 2 + 0.02 * 2)

    manual = tmp_path / "failures.toml"
    manual.write_text('[[tag]]\nissue = "acme__widgets-1"\ncategory = "misread_issue"\n')
    report = build_report(out, manual=load_manual_tags(manual), cutoffs=[date(2025, 6, 1)])
    assert "| repro | 2 | 100.0% ± 0.0% |" in report
    assert "| direct | 2 |" in report and "Cost by model" in report
    assert "| m | " in report or "| Arm | m |" in report  # the model the fake reported
    assert "## By issue creation date" in report
    assert "(no unresolved runs)" in report  # resolved runs are not failures, tagged or not


def test_finished_runs_are_skipped_on_rerun(real_issue, exp, env, tmp_path):
    go(exp, [real_issue(1)], env, tmp_path, [*REPRO, *DIRECT, *REPRO, *DIRECT])
    again = go(exp, [real_issue(1)], env, tmp_path, [])  # no scripted replies: nothing may run
    assert again.ran == [] and len(again.skipped) == 4


def test_spending_guard_stops_cleanly_and_resume_continues(real_issue, exp, env, tmp_path):
    # distinct text, or the second issue's prompts would replay the first's from the cache
    issues = [real_issue(1), real_issue(2, body="A different report of the same bug.")]
    first = go(exp, issues, env, tmp_path, [*REPRO, *REPRO], max_total_usd=0.15, repeats=1)
    assert first.stopped and "spending guard" in first.stopped
    assert first.spent_usd == pytest.approx(0.08)  # two issues of 0.04; a third would risk 0.1
    out = tmp_path / "out" / "demo"
    partial = json.loads((out / "repro-0" / "results.json").read_text())
    assert partial["complete"] is True  # both issues of arm repro finished...
    assert (
        not (out / "direct-0" / "results.json").exists()
        or not json.loads((out / "direct-0" / "results.json").read_text())["complete"]
    )  # ...the guard fired before the next arm got going
    assert "spending guard" in json.dumps(
        json.loads((out / "direct-0" / "results.json").read_text())["config"]["stopped"]
    )
    assert "STOPPED EARLY" in (out / "direct-0" / "summary.md").read_text()

    # The cap counts what earlier sessions billed: 0.08 already, so a 0.15 cap still blocks.
    blocked = go(exp, issues, env, tmp_path, [], max_total_usd=0.15, repeats=1)
    assert blocked.stopped and blocked.ran == ["direct-0"]
    resumed = go(exp, issues, env, tmp_path, [*DIRECT, *DIRECT], repeats=1)
    assert resumed.skipped == ["repro-0"] and not resumed.stopped
    assert resumed.spent_usd == pytest.approx(0.08 + 0.04)
    report = build_report(out)
    assert "WARNING" not in report


def test_resume_refuses_changed_settings(real_issue, exp, env, tmp_path):
    go(exp, [real_issue(1)], env, tmp_path, [*REPRO, *DIRECT], repeats=1)
    exp.arms[0].model = "other"
    with pytest.raises(ExperimentError, match="different arms"):
        go(exp, [real_issue(1)], env, tmp_path, [], repeats=1)


def test_test_split_needs_milestone(real_issue, exp, env, tmp_path):
    test_issue = real_issue(1, split="test")
    with pytest.raises(ExperimentError, match="--milestone"):
        go(exp, [test_issue], env, tmp_path, [], split="test")
    with pytest.raises(ExperimentError, match="No issues"):
        go(exp, [], env, tmp_path, [])


def test_cached_responses_are_not_rebilled_when_an_issue_reruns(real_issue, exp, env, tmp_path):
    cache, sandboxes = env
    llm = FakeLLM([*REPRO])
    issues = [real_issue(1)]
    one = type(exp)(**{**exp.model_dump(), "arms": [exp.arms[0].model_dump()]})
    run_experiment(
        one, issues, cache, llm, sandboxes, tmp_path / "out", tmp_path / "llm", repeats=1
    )
    run = tmp_path / "out" / "demo" / "repro-0"
    (run / "rows.jsonl").write_text("")  # as if killed before the row was saved
    (run / "results.json").unlink()
    fresh = FakeLLM([])  # any real call would raise: everything must come from the cache
    again = run_experiment(
        one, issues, cache, fresh, sandboxes, tmp_path / "out", tmp_path / "llm", repeats=1
    )
    assert (
        again.ran == ["repro-0"] and fresh.requests == [] and again.spent_usd == pytest.approx(0.04)
    )


def _variant(exp, name, arms):
    return type(exp)(**{**exp.model_dump(), "name": name, "arms": arms})


def test_an_identical_arm_can_reuse_another_experiments_runs(real_issue, exp, env, tmp_path):
    issues = [real_issue(1)]
    repro = exp.arms[0].model_dump()
    first = _variant(exp, "first", [repro])
    second = _variant(
        exp,
        "second",
        [
            {**repro, "name": "same", "reuse": "first/repro"},
            exp.arms[1].model_dump(),
        ],
    )
    with pytest.raises(ExperimentError, match="has not been run yet"):
        go(second, issues, env, tmp_path, [], repeats=1)
    go(first, issues, env, tmp_path, REPRO, repeats=1)
    result = go(second, issues, env, tmp_path, DIRECT, repeats=1)
    assert result.ran == ["direct-0"] and result.plan.arms == {"direct": 0.1}
    report = build_report(tmp_path / "out" / "second")
    assert "| same | 1 |" in report and "| direct | 1 |" in report


def test_reuse_is_refused_when_settings_or_issues_differ(real_issue, exp, env, tmp_path):
    issues = [real_issue(1)]
    repro = exp.arms[0].model_dump()
    go(_variant(exp, "first", [repro]), issues, env, tmp_path, REPRO, repeats=1)
    changed = _variant(
        exp,
        "c1",
        [
            {
                **repro,
                "name": "x",
                "reuse": "first/repro",
                "mode": "fix-directly",
                "reproduce_model": None,
            }
        ],
    )
    with pytest.raises(ExperimentError, match="settings differ"):
        go(changed, issues, env, tmp_path, [], repeats=1)
    other_issues = [real_issue(1), real_issue(2, body="different")]
    same = _variant(exp, "c2", [{**repro, "name": "x", "reuse": "first/repro"}])
    with pytest.raises(ExperimentError, match="different issues"):
        go(same, other_issues, env, tmp_path, [], repeats=1)
