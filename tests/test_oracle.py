"""Evaluator controls: the real fix must resolve, a no-op must not (ADR 0014)."""

import json

import pytest

from patchwork.eval import NoopSolver, OracleSolver, run_eval
from patchwork.repo import RepoCache
from patchwork.sandbox import LocalSandboxProvider


@pytest.fixture
def env(local_remote, tmp_path):
    root, _, _ = local_remote
    cache = RepoCache(tmp_path / "cache", remote_template=str(root / "{repo}"))
    return cache, LocalSandboxProvider({"PYTHONPATH": "src"}), tmp_path / "runs"


def run(solver, issues, env):
    cache, provider, runs = env
    run_dir = run_eval(issues, solver, cache, runs, split="dev", sandboxes=provider, run_id="r")
    return json.loads((run_dir / "results.json").read_text())


def test_oracle_resolves_the_issue(real_issue, env):
    issue = real_issue()
    results = run(OracleSolver([issue]), [issue], env)
    row = results["issues"][0]
    assert row["outcome"]["kind"] == "patch" and row["resolution"]["resolved"]
    assert row["cost_usd"] == 0
    assert set(row["resolution"]["suite_s"]) == {"base", "gold", "patched"}


def test_noop_comment_patch_applies_but_does_not_resolve(real_issue, env):
    issue = real_issue()
    row = run(NoopSolver([issue]), [issue], env)["issues"][0]
    res = row["resolution"]
    assert res["evaluable"] and res["applied"] is True
    assert not res["resolved"] and "fail-to-pass" in res["reason"]


def test_empty_patch_does_not_resolve(real_issue, env):
    issue = real_issue()
    row = run(NoopSolver([issue], empty=True), [issue], env)["issues"][0]
    assert not row["resolution"]["resolved"] and row["resolution"]["reason"] == "no patch"
