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
