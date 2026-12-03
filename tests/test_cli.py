from patchwork.cli import main
from patchwork.dataset import write_issues
from patchwork.repo import RepoCache


def test_eval_refuses_test_split_without_milestone(tmp_path, capsys):
    assert main(["--data", str(tmp_path), "eval", "--split", "test"]) == 2
    assert "--milestone" in capsys.readouterr().err


def test_eval_without_dataset_explains_next_step(tmp_path, capsys):
    assert main(["--data", str(tmp_path), "eval"]) == 2
    assert "patchwork mine" in capsys.readouterr().err


def test_eval_and_show(local_remote, make_issue, tmp_path, capsys):
    root, base, fix = local_remote
    data, cache, runs = tmp_path / "data", tmp_path / "cache", tmp_path / "runs"
    write_issues(data / "issues" / "acme__widgets.jsonl", [make_issue(1, base, fix, split="dev")])
    # Pre-populate the clone so the CLI never needs to reach GitHub.
    RepoCache(cache, remote_template=str(root / "{repo}")).ensure_clone("acme/widgets")

    assert main(["--data", str(data), "--cache", str(cache), "eval", "--runs", str(runs)]) == 0
    assert "File recall@5 | 100.0%" in capsys.readouterr().out
    [run_dir] = runs.iterdir()
    assert main(["show", str(run_dir)]) == 0
    assert "acme__widgets-1" in capsys.readouterr().out


def test_agent_solver_needs_an_api_key(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    write_issues(tmp_path / "issues" / "x.jsonl", [_issue_stub()])
    assert main(["--data", str(tmp_path), "eval", "--solver", "agent"]) == 2
    assert "ANTHROPIC_API_KEY" in capsys.readouterr().err


def test_agent_solver_needs_docker(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    monkeypatch.setattr("patchwork.sandbox.docker_available", lambda *a, **k: False)
    write_issues(tmp_path / "issues" / "x.jsonl", [_issue_stub()])
    assert main(["--data", str(tmp_path), "eval", "--solver", "agent"]) == 2
    assert "Docker" in capsys.readouterr().err


def test_agent_solver_end_to_end_reports_reproduction(
    local_remote, make_issue, tmp_path, monkeypatch, capsys
):
    import subprocess

    from patchwork.eval import AgentSolver
    from patchwork.llm import FakeLLM, LLMResponse, ToolCall, Usage
    from patchwork.sandbox import LocalSandboxProvider

    root, base, fix = local_remote
    patch = subprocess.run(
        ["git", "diff", base, fix, "--", "src"],
        cwd=root / "acme" / "widgets",
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    data, cache, runs = tmp_path / "data", tmp_path / "cache", tmp_path / "runs"
    issue = make_issue(1, base, fix, split="dev", fix_patch=patch)
    write_issues(data / "issues" / "acme__widgets.jsonl", [issue])
    RepoCache(cache, remote_template=str(root / "{repo}")).ensure_clone("acme/widgets")
    test = (
        "from widgets.parser import parse_option\n\n\n"
        "def test_eq():\n    assert parse_option('a=b=c') == ['a', 'b=c']\n"
    )

    def turn(name, call_id, **arguments):
        return LLMResponse(
            model="m",
            tool_calls=[ToolCall(id=call_id, name=name, arguments=arguments)],
            usage=Usage(tokens_in=10, tokens_out=5, cost_usd=0.01),
        )

    llm = FakeLLM(
        [
            turn("write_file", "1", path="tests/test_repro.py", content=test),
            turn("submit_reproduction", "2", test_path="tests/test_repro.py", summary="s"),
        ]
    )
    monkeypatch.setattr(
        "patchwork.cli.build_agent",
        lambda args: (
            AgentSolver(llm, model=args.model),
            LocalSandboxProvider({"PYTHONPATH": "src"}),
        ),
    )
    code = main(
        [
            "--data",
            str(data),
            "--cache",
            str(cache),
            "eval",
            "--solver",
            "agent",
            "--runs",
            str(runs),
        ]
    )
    out = capsys.readouterr().out
    assert code == 0
    assert "repro valid" in out
    assert "Valid reproduction rate | 100.0% | 1" in out


def _issue_stub():
    from datetime import UTC, datetime

    from patchwork.dataset.schema import Issue

    return Issue(
        id="a__b-1",
        repo="a/b",
        number=1,
        title="t",
        body="b",
        labels=[],
        created_at=datetime(2025, 1, 1, tzinfo=UTC),
        base_commit="0" * 40,
        fix_pr=2,
        fix_commit="1" * 40,
        src_files_changed=[],
        test_files_changed=[],
        fix_patch="x",
        test_patch="",
        split="dev",
    )


def test_agent_solver_rejects_unpriced_model(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    write_issues(tmp_path / "issues" / "x.jsonl", [_issue_stub()])
    assert main(["--data", str(tmp_path), "eval", "--solver", "agent", "--model", "mystery"]) == 2
    assert "No pricing" in capsys.readouterr().err


def test_agent_fsm_end_to_end_prints_resolution(
    local_remote, real_issue, tmp_path, monkeypatch, capsys
):
    from patchwork.eval import FsmSolver
    from patchwork.llm import FakeLLM
    from patchwork.sandbox import LocalSandboxProvider
    from tests.helpers import GOOD_EDIT, REPRO_TEST, call, reply

    root, _, _ = local_remote
    data, cache, runs = tmp_path / "data", tmp_path / "cache", tmp_path / "runs"
    write_issues(data / "issues" / "acme__widgets.jsonl", [real_issue()])
    RepoCache(cache, remote_template=str(root / "{repo}")).ensure_clone("acme/widgets")
    llm = FakeLLM(
        [
            reply(call("write_file", "1", path="tests/test_repro.py", content=REPRO_TEST)),
            reply(call("submit_reproduction", "2", test_path="tests/test_repro.py", summary="s")),
            reply(call("edit_file", "3", **GOOD_EDIT)),
            reply(call("submit_patch", "4", summary="s")),
        ]
    )
    seen = {}

    def fake_build(args):
        seen["args"] = args
        solver = FsmSolver(llm, model=args.model, mode=args.mode.replace("-", "_"))
        return solver, LocalSandboxProvider({"PYTHONPATH": "src"})

    monkeypatch.setattr("patchwork.cli.build_agent", fake_build)
    argv = ["--data", str(data), "--cache", str(cache), "eval", "--runs", str(runs)]
    assert main([*argv, "--solver", "agent-fsm", "--mode", "reproduce-first"]) == 0
    out = capsys.readouterr().out
    assert "patch resolved" in out
    assert "Resolution rate | 100.0%" in out
    assert (seen["args"].budget_steps, seen["args"].budget_usd) == (40, 2.0)


def test_agent_loop_options_and_test_split_guard(tmp_path, capsys):
    write_issues(tmp_path / "issues" / "x.jsonl", [_issue_stub()])
    args = ["--data", str(tmp_path), "eval", "--solver", "agent-loop", "--split", "test"]
    assert main(args) == 2
    assert "--milestone" in capsys.readouterr().err  # held out, whatever the solver


def test_oracle_is_gated_on_the_test_split(tmp_path, capsys):
    write_issues(tmp_path / "issues" / "x.jsonl", [_issue_stub()])
    args = ["--data", str(tmp_path), "eval", "--solver", "oracle", "--split", "test"]
    assert main(args) == 2
    assert "--milestone" in capsys.readouterr().err


def test_eval_dry_run_prints_the_worst_case_and_runs_nothing(tmp_path, capsys):
    write_issues(tmp_path / "issues" / "x.jsonl", [_issue_stub()])
    base = ["--data", str(tmp_path), "eval", "--dry-run", "--split", "dev"]
    assert (
        main([*base, "--solver", "agent-fsm", "--budget-usd", "1.5", "--max-total-usd", "10"]) == 0
    )
    out = capsys.readouterr().out
    assert "1 issues x 1 arm x 1 repeat" in out and "$1.50" in out and "$10.00" in out
    assert "nothing was run" in out
    assert main([*base, "--solver", "baseline"]) == 0
    assert "$0.00" in capsys.readouterr().out


def test_eval_dry_run_still_gates_the_test_split(tmp_path, capsys):
    write_issues(tmp_path / "issues" / "x.jsonl", [_issue_stub()])
    assert main(["--data", str(tmp_path), "eval", "--dry-run", "--split", "test"]) == 2
    assert "--milestone" in capsys.readouterr().err


def test_max_total_usd_stops_an_eval_run_and_records_it(
    local_remote, real_issue, tmp_path, monkeypatch, capsys
):
    import json

    from patchwork.eval import FsmSolver
    from patchwork.llm import FakeLLM
    from patchwork.sandbox import LocalSandboxProvider
    from tests.helpers import GOOD_EDIT, REPRO_TEST, call, reply

    root, _, _ = local_remote
    data, cache, runs = tmp_path / "data", tmp_path / "cache", tmp_path / "runs"
    issues = [real_issue(1), real_issue(2, body="another report")]
    write_issues(data / "issues" / "acme__widgets.jsonl", issues)
    RepoCache(cache, remote_template=str(root / "{repo}")).ensure_clone("acme/widgets")
    script = [
        reply(call("write_file", "1", path="tests/test_repro.py", content=REPRO_TEST)),
        reply(call("submit_reproduction", "2", test_path="tests/test_repro.py", summary="s")),
        reply(call("edit_file", "3", **GOOD_EDIT)),
        reply(call("submit_patch", "4", summary="s")),
    ]
    llm = FakeLLM(script * 2)
    monkeypatch.setattr(
        "patchwork.cli.build_agent",
        lambda args: (FsmSolver(llm, model="m"), LocalSandboxProvider({"PYTHONPATH": "src"})),
    )
    argv = ["--data", str(data), "--cache", str(cache), "eval", "--runs", str(runs)]
    argv += ["--solver", "agent-fsm", "--budget-usd", "0.5", "--max-total-usd", "0.5"]
    assert main(argv) == 0
    out = capsys.readouterr().out
    assert "STOPPED EARLY (spending guard" in out
    (results,) = runs.glob("*/results.json")
    data = json.loads(results.read_text())
    assert data["complete"] is False and len(data["issues"]) == 1
    assert data["config"]["stopped"]["planned"] == 2


def test_experiment_dry_run_and_gate(tmp_path, capsys):
    cfg = tmp_path / "e.toml"
    cfg.write_text('name = "e"\nsplit = "test"\n[[arm]]\nname="a"\nsolver="agent-fsm"\nmodel="m"\n')
    write_issues(tmp_path / "issues" / "x.jsonl", [_issue_stub()])
    argv = ["--data", str(tmp_path), "experiment", str(cfg), "--out", str(tmp_path / "out")]
    assert main(argv) == 2
    assert "--milestone" in capsys.readouterr().err
    assert main([*argv, "--split", "dev", "--dry-run", "--repeats", "3"]) == 0
    out = capsys.readouterr().out
    assert "1 issues x 1 arms x 3 repeats = 3" in out and "$6.00" in out


def test_compare_command_reports_and_bad_input_exits_2(tmp_path, capsys):
    assert main(["compare", "nope", "--out", str(tmp_path)]) == 2
    assert "not a directory" in capsys.readouterr().err
