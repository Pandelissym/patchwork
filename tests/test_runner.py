import json

from patchwork.eval.baselines import BaselineSolver
from patchwork.eval.runner import run_eval, select_issues
from patchwork.eval.solver import TriageResult
from patchwork.repo import RepoCache
from patchwork.trace import read_trace


def test_run_eval_end_to_end(local_remote, make_issue, tmp_path):
    root, base, fix = local_remote
    issues = [
        make_issue(1, base, fix, split="dev"),
        make_issue(2, base, fix, split="dev", category=None),
        make_issue(3, base, fix, split="test"),
    ]
    cache = RepoCache(tmp_path / "cache", remote_template=str(root / "{repo}"))

    run_dir = run_eval(issues, BaselineSolver(), cache, tmp_path / "runs", split="dev", run_id="r1")

    results = json.loads((run_dir / "results.json").read_text())
    assert results["config"]["solver"] == "baseline"
    assert {r["id"] for r in results["issues"]} == {"acme__widgets-1", "acme__widgets-2"}
    metrics = results["metrics"]
    assert metrics["n_issues"] == 2
    assert metrics["n_errors"] == 0
    assert metrics["triage"] == {"label_accuracy": 1.0, "n_labeled": 1}
    assert metrics["localize"]["recall@1"] == 1.0
    assert metrics["fix"]["resolution_rate"] is None
    assert (run_dir / "summary.md").read_text().startswith("# Run `r1`")

    events = read_trace(run_dir / "traces" / "acme__widgets-1.jsonl")
    assert [(e.stage, e.kind) for e in events if e.kind != "tool_call"] == [
        ("triage", "stage_start"),
        ("triage", "stage_end"),
        ("triage", "result"),
        ("localize", "stage_start"),
        ("localize", "stage_end"),
        ("localize", "result"),
    ]
    # The snapshot the agent sees is pre-fix and has no git history that could leak the fix.
    snapshot = cache.export("acme/widgets", base)
    assert not (snapshot / ".git").exists()
    assert "split('=')" in (snapshot / "src/widgets/parser.py").read_text()


class ExplodingTriage(BaselineSolver):
    name = "exploding"

    def triage(self, task, ctx) -> TriageResult:
        raise ValueError("model returned garbage")


def test_stage_errors_are_recorded_not_raised(local_remote, make_issue, tmp_path):
    root, base, fix = local_remote
    issues = [make_issue(1, base, fix, split="dev"), make_issue(2, "0" * 40, fix, split="dev")]
    cache = RepoCache(tmp_path / "cache", remote_template=str(root / "{repo}"))

    run_dir = run_eval(issues, ExplodingTriage(), cache, tmp_path / "runs", split="dev")

    rows = {r["id"]: r for r in json.loads((run_dir / "results.json").read_text())["issues"]}
    assert rows["acme__widgets-1"]["errors"] == {"triage": "ValueError: model returned garbage"}
    assert rows["acme__widgets-1"]["hits"]["@1"] is True  # localize still ran
    assert set(rows["acme__widgets-2"]["errors"]) == {"triage", "localize"}  # unknown commit
    events = read_trace(run_dir / "traces" / "acme__widgets-1.jsonl")
    assert any(e.kind == "error" and e.stage == "triage" for e in events)


def test_select_issues_is_deterministic_and_limited(local_remote, make_issue):
    _, base, fix = local_remote
    issues = [make_issue(n, base, fix, split="dev") for n in range(20)]
    first = select_issues(issues, "dev", 5)
    assert len(first) == 5
    assert first == select_issues(list(reversed(issues)), "dev", 5)
    assert select_issues(issues, "test", None) == []


def test_back_to_back_runs_get_distinct_ids(local_remote, make_issue, tmp_path):
    root, base, fix = local_remote
    issues = [make_issue(1, base, fix, split="dev")]
    cache = RepoCache(tmp_path / "cache", remote_template=str(root / "{repo}"))
    dirs = {run_eval(issues, BaselineSolver(), cache, tmp_path / "runs", split="dev") for _ in "ab"}
    assert len(dirs) == 2
