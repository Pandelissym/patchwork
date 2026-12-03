"""replay-issue planning and export-dataset, offline."""

import json

import pytest

from patchwork.app.replay import apply_replay, plan_replay
from patchwork.cli import main
from patchwork.dataset import write_issues

FORK = frozenset({"me/click"})


@pytest.fixture
def issue(make_issue, local_remote):
    _, base, fix = local_remote
    iss = make_issue(5, base, fix)
    return iss.model_copy(
        update={
            "repo": "pallets/click",
            "title": "@octocat crash",
            "body": "see #9 @bob",
            "fix_patch": "SECRET FIX",
            "test_patch": "SECRET TEST",
        }
    )


class Writer:
    def __init__(self):
        self.calls = []

    def create_branch(self, repo, branch, sha):
        self.calls.append(("branch", repo, branch, sha))

    def create_issue(self, repo, title, body, labels):
        self.calls.append(("issue", repo, title, body, labels))
        return "https://github.com/me/click/issues/1"


def test_plan_copies_text_safely_and_never_the_fix(issue):
    plan = plan_replay(issue, "me/click", allowed=FORK)
    text = plan.describe()
    assert "SECRET" not in text and issue.fix_commit not in text
    assert "@octocat" not in text and "@bob" not in text
    assert plan.base_sha == issue.base_commit and plan.branch == "demo/click-5"
    assert plan.labels == ("patchwork", "base:demo/click-5")


@pytest.mark.parametrize("fork", ["pallets/click", "other/fork", "not-a-repo"])
def test_plan_refuses_upstream_and_unlisted_forks(issue, fork):
    with pytest.raises(ValueError):
        plan_replay(issue, fork, allowed=FORK | {"pallets/click"})


def test_apply_creates_branch_before_labelled_issue(issue):
    w = Writer()
    apply_replay(plan_replay(issue, "me/click", allowed=FORK), w)
    assert [c[0] for c in w.calls] == ["branch", "issue"]


def test_cli_replay_is_a_dry_run_by_default(issue, tmp_path, monkeypatch, capsys):
    write_issues(tmp_path / "data" / "issues" / "x.jsonl", [issue])
    monkeypatch.setenv("PATCHWORK_ALLOWED_REPOS", "me/click")
    monkeypatch.delenv("PATCHWORK_REPLAY_TOKEN", raising=False)
    rc = main(["--data", str(tmp_path / "data"), "replay-issue", issue.id, "--fork", "me/click"])
    assert rc == 0 and "Dry run" in capsys.readouterr().out
    rc = main(
        [
            "--data",
            str(tmp_path / "data"),
            "replay-issue",
            issue.id,
            "--fork",
            "me/click",
            "--apply",
        ]
    )
    assert rc == 2  # no token: refuses before any network call


def test_export_dataset(issue, tmp_path):
    write_issues(tmp_path / "data" / "issues" / "x.jsonl", [issue])
    out = tmp_path / "out"
    assert main(["--data", str(tmp_path / "data"), "export-dataset", "--out", str(out)]) == 0
    manifest = json.loads((out / "manifest.json").read_text())
    assert manifest["issues"] == 1 and manifest["licences"] == {"pallets/click": "BSD-3-Clause"}
    task = json.loads((out / "tasks.jsonl").read_text())
    assert set(task) == {"id", "repo", "number", "title", "body", "base_commit", "split"}
    assert "SECRET FIX" in (out / "issues.jsonl").read_text()
    assert "SECRET" not in (out / "tasks.jsonl").read_text()


def test_cli_replay_bad_base_commit_is_an_error_not_a_traceback(issue, tmp_path, monkeypatch):
    bad = issue.model_copy(update={"base_commit": "nothex"})
    write_issues(tmp_path / "data" / "issues" / "x.jsonl", [bad])
    monkeypatch.setenv("PATCHWORK_ALLOWED_REPOS", "me/click")
    rc = main(["--data", str(tmp_path / "data"), "replay-issue", bad.id, "--fork", "me/click"])
    assert rc == 2
