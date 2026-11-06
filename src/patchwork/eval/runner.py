"""Runs a solver over dataset issues and writes ``results.json`` plus per-issue traces."""

from __future__ import annotations

import hashlib
import json
import subprocess
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from statistics import median
from typing import Any

from pydantic import BaseModel

from patchwork.dataset.schema import Issue
from patchwork.eval.metrics import hit_at_k, label_accuracy, mean
from patchwork.eval.solver import RunContext, Solver, Task
from patchwork.repo import RepoCache
from patchwork.trace import TraceWriter

K_VALUES = (1, 5, 10)


class IssueResult(BaseModel):
    id: str
    repo: str
    split: str
    gold_category: str | None
    pred_category: str | None = None
    gold_files: list[str]
    ranked_files: list[str] = []
    n_candidates: int | None = None  # files the solver ranked; recall@k is trivial if <= k
    hits: dict[str, bool] = {}
    errors: dict[str, str] = {}
    duration_s: float = 0.0


def select_issues(issues: list[Issue], split: str, limit: int | None) -> list[Issue]:
    """Filter by split, then take a deterministic pseudo-random sample spread across repos."""
    pool = [i for i in issues if split == "all" or i.split == split]
    pool.sort(key=lambda i: hashlib.sha256(i.id.encode()).hexdigest())
    return pool[:limit] if limit else pool


def _run_stage[T](name: str, ctx: RunContext, fn: Callable[[], T]) -> T:
    ctx.stage = name
    ctx.trace.emit(name, "stage_start")
    start = time.perf_counter()
    try:
        result = fn()
    except Exception as exc:
        ctx.trace.emit(
            name,
            "error",
            result=f"{type(exc).__name__}: {exc}",
            duration_ms=(time.perf_counter() - start) * 1000,
        )
        raise
    ctx.trace.emit(name, "stage_end", duration_ms=(time.perf_counter() - start) * 1000)
    return result


def run_issue(
    issue: Issue, solver: Solver, cache: RepoCache, run_dir: Path, run_id: str
) -> IssueResult:
    row = IssueResult(
        id=issue.id,
        repo=issue.repo,
        split=issue.split,
        gold_category=issue.category,
        gold_files=issue.src_files_changed,
    )
    task = Task.from_issue(issue)
    start = time.perf_counter()
    with TraceWriter(run_dir, run_id, issue.id) as trace:
        ctx = RunContext(trace=trace)
        try:
            triage = _run_stage("triage", ctx, lambda: solver.triage(task, ctx))
            row.pred_category = triage.category
            trace.emit("triage", "result", result=triage.model_dump())
        except Exception as exc:
            row.errors["triage"] = f"{type(exc).__name__}: {exc}"
        try:
            repo_path = cache.export(issue.repo, issue.base_commit)
            ranked = _run_stage("localize", ctx, lambda: solver.localize(task, repo_path, ctx))
            row.ranked_files = ranked[: max(K_VALUES)]
            row.n_candidates = len(ranked)
            row.hits = {f"@{k}": hit_at_k(ranked, issue.src_files_changed, k) for k in K_VALUES}
            trace.emit("localize", "result", result={"top": row.ranked_files, "hits": row.hits})
        except Exception as exc:
            row.errors["localize"] = f"{type(exc).__name__}: {exc}"
    row.duration_s = round(time.perf_counter() - start, 3)
    return row


def aggregate(rows: list[IssueResult]) -> dict[str, Any]:
    localized = [r for r in rows if r.hits]
    return {
        "n_issues": len(rows),
        "n_errors": sum(bool(r.errors) for r in rows),
        "triage": {
            "label_accuracy": label_accuracy((r.pred_category, r.gold_category) for r in rows),
            "n_labeled": sum(r.gold_category is not None for r in rows),
        },
        "localize": {
            **{f"recall@{k}": mean(r.hits[f"@{k}"] for r in localized) for k in K_VALUES},
            "n_scored": len(localized),
            "median_candidates": median(r.n_candidates or 0 for r in localized)
            if localized
            else None,
        },
        # Filled in by later phases; present now so the results schema stays stable.
        "reproduce": {"valid_repro_rate": None},
        "fix": {"resolution_rate": None},
        "escalate": {"escalation_precision": None},
        "cost": {"usd_total": 0.0, "usd_per_issue": 0.0},
    }


def _git_sha() -> str | None:
    out = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True)
    if out.returncode != 0:
        return None
    return out.stdout.strip() or None


def _fmt(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.1%}"


def render_summary(results: dict[str, Any]) -> str:
    m, cfg = results["metrics"], results["config"]
    lines = [
        f"# Run `{results['run_id']}`",
        "",
        f"Solver `{cfg['solver']}` · split `{cfg['split']}` · {m['n_issues']} issues"
        f" · {m['n_errors']} with errors · commit `{cfg['git_sha'] or 'unknown'}`",
        "",
        "| Stage | Metric | Value | n |",
        "| --- | --- | --- | --- |",
        f"| Triage | Label accuracy | {_fmt(m['triage']['label_accuracy'])}"
        f" | {m['triage']['n_labeled']} |",
    ]
    for k in K_VALUES:
        lines.append(
            f"| Localize | File recall@{k} | {_fmt(m['localize'][f'recall@{k}'])}"
            f" | {m['localize']['n_scored']} |"
        )
    lines += [
        "",
        f"Median candidate files per issue: {m['localize']['median_candidates']}",
        "",
        "| Issue | Gold files | Candidates | Top-5 hit | Errors |",
        "| --- | --- | --- | --- | --- |",
    ]
    for r in results["issues"]:
        hit = r["hits"].get("@5")
        mark = "-" if hit is None else ("yes" if hit else "no")
        errs = "; ".join(f"{k}: {v}" for k, v in r["errors"].items()) or ""
        lines.append(
            f"| {r['id']} | {', '.join(r['gold_files'])} | {r['n_candidates']} | {mark} | {errs} |"
        )
    return "\n".join(lines) + "\n"


def run_eval(
    issues: list[Issue],
    solver: Solver,
    cache: RepoCache,
    runs_root: Path,
    *,
    split: str,
    limit: int | None = None,
    run_id: str | None = None,
    on_issue: Callable[[IssueResult], None] | None = None,
) -> Path:
    selected = select_issues(issues, split, limit)
    started_at = datetime.now(UTC)
    if run_id is None:
        stem = f"{started_at:%Y%m%d-%H%M%S}-{solver.name}"
        run_id, n = stem, 1
        while (runs_root / run_id).exists():  # two runs started in the same second
            n += 1
            run_id = f"{stem}-{n}"
    run_dir = runs_root / run_id
    run_dir.mkdir(parents=True, exist_ok=False)
    rows = []
    for issue in selected:
        row = run_issue(issue, solver, cache, run_dir, run_id)
        rows.append(row)
        if on_issue:
            on_issue(row)
    results = {
        "run_id": run_id,
        "config": {
            "solver": solver.name,
            "split": split,
            "limit": limit,
            "git_sha": _git_sha(),
            "started_at": started_at.isoformat(timespec="seconds"),
        },
        "metrics": aggregate(rows),
        "issues": [r.model_dump() for r in rows],
    }
    (run_dir / "results.json").write_text(json.dumps(results, indent=2) + "\n")
    (run_dir / "summary.md").write_text(render_summary(results))
    return run_dir
