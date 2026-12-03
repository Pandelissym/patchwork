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
from patchwork.eval.metrics import hit_at_k, mean
from patchwork.eval.repro_check import ReproCheck, check_reproduction
from patchwork.eval.solver import Reproducer, RunContext, Solver, Task
from patchwork.llm import Usage
from patchwork.repo import RepoCache
from patchwork.sandbox import SandboxProvider
from patchwork.stages.reproduce import ReproductionResult
from patchwork.trace import TraceWriter

K_VALUES = (1, 5, 10)


class IssueResult(BaseModel):
    id: str
    repo: str
    split: str
    gold_files: list[str]
    ranked_files: list[str] = []
    n_candidates: int | None = None  # files the solver ranked; recall@k is trivial if <= k
    hits: dict[str, bool] = {}
    errors: dict[str, str] = {}
    reproduce_attempted: bool = False
    reproduction: ReproductionResult | None = None
    repro_check: ReproCheck | None = None
    tokens_in: int = 0
    tokens_out: int = 0
    cost_usd: float = 0.0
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
    issue: Issue,
    solver: Solver,
    cache: RepoCache,
    run_dir: Path,
    run_id: str,
    sandboxes: SandboxProvider | None = None,
) -> IssueResult:
    row = IssueResult(
        id=issue.id,
        repo=issue.repo,
        split=issue.split,
        gold_files=issue.src_files_changed,
    )
    task = Task.from_issue(issue)  # the solver only ever gets this, never the Issue
    start = time.perf_counter()
    with TraceWriter(run_dir, run_id, issue.id) as trace:
        ctx = RunContext(trace=trace)
        repo_path: Path | None = None
        try:
            repo_path = cache.export(issue.repo, issue.base_commit)
            ranked = _run_stage("localize", ctx, lambda: solver.localize(task, repo_path, ctx))
            row.ranked_files = ranked[: max(K_VALUES)]
            row.n_candidates = len(ranked)
            row.hits = {f"@{k}": hit_at_k(ranked, issue.src_files_changed, k) for k in K_VALUES}
            trace.emit("localize", "result", result={"top": row.ranked_files, "hits": row.hits})
        except Exception as exc:
            row.errors["localize"] = f"{type(exc).__name__}: {exc}"
        if sandboxes is not None and repo_path is not None and isinstance(solver, Reproducer):
            _reproduce_and_check(issue, task, solver, repo_path, sandboxes, ctx, row)
    row.duration_s = round(time.perf_counter() - start, 3)
    return row


def _reproduce_and_check(
    issue: Issue,
    task: Task,
    solver: Reproducer,
    repo_path: Path,
    sandboxes: SandboxProvider,
    ctx: RunContext,
    row: IssueResult,
) -> None:
    """Both stages record failures in the row; neither can crash the run."""
    row.reproduce_attempted = True
    usage = Usage()

    def attempt() -> ReproductionResult:
        # The agent works in a sandbox holding a copy of the export; the copy is destroyed after.
        with sandboxes.open(issue.repo, issue.base_commit, repo_path) as sandbox:
            return solver.reproduce(task, sandbox, ctx, usage)

    try:
        row.reproduction = _run_stage("reproduce", ctx, attempt)
        ctx.trace.emit("reproduce", "result", result=row.reproduction.model_dump(exclude={"files"}))
    except Exception as exc:
        row.errors["reproduce"] = f"{type(exc).__name__}: {exc}"
    finally:
        row.tokens_in += usage.tokens_in
        row.tokens_out += usage.tokens_out
        row.cost_usd += usage.cost_usd
    if row.reproduction is None:
        return
    reproduction = row.reproduction
    try:
        row.repro_check = _run_stage(
            "repro_check",
            ctx,
            lambda: check_reproduction(reproduction, issue, repo_path, sandboxes),
        )
        ctx.trace.emit(
            "repro_check", "result", result=row.repro_check.model_dump(exclude_none=True)
        )
    except Exception as exc:
        row.errors["repro_check"] = f"{type(exc).__name__}: {exc}"


def aggregate(rows: list[IssueResult]) -> dict[str, Any]:
    localized = [r for r in rows if r.hits]
    attempted = [r for r in rows if r.reproduce_attempted]
    valid = {r.id for r in attempted if r.repro_check and r.repro_check.valid}
    cost = sum(r.cost_usd for r in rows)
    return {
        "n_issues": len(rows),
        "n_errors": sum(bool(r.errors) for r in rows),
        "localize": {
            **{f"recall@{k}": mean(r.hits[f"@{k}"] for r in localized) for k in K_VALUES},
            "n_scored": len(localized),
            "median_candidates": median(r.n_candidates or 0 for r in localized)
            if localized
            else None,
        },
        # Filled in by later phases; present now so the results schema stays stable.
        "reproduce": {
            "valid_repro_rate": mean(r.id in valid for r in attempted),
            "n_attempted": len(attempted),
            "n_valid": len(valid),
            "n_stage_errors": sum(
                "reproduce" in r.errors or "repro_check" in r.errors for r in attempted
            ),
            "n_submitted": sum(
                bool(r.reproduction and r.reproduction.status == "submitted") for r in attempted
            ),
        },
        "fix": {"resolution_rate": None},
        "escalate": {"escalation_precision": None},
        "cost": {
            "usd_total": round(cost, 6),
            "usd_per_issue": round(cost / len(rows), 6) if rows else 0.0,
            "tokens_in": sum(r.tokens_in for r in rows),
            "tokens_out": sum(r.tokens_out for r in rows),
        },
    }


def _git_sha() -> str | None:
    out = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True)
    if out.returncode != 0:
        return None
    return out.stdout.strip() or None


def _fmt(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.1%}"


def repro_label(row: dict[str, Any]) -> str:
    if not row["reproduce_attempted"]:
        return "-"
    check = row["repro_check"]
    if check is None:
        return "error" if "reproduce" in row["errors"] else "not checked"
    return "valid" if check["valid"] else f"invalid: {check['reason']}"


def _cell(text: str) -> str:
    """Make free text safe inside a markdown table cell."""
    return " ".join(text.replace("|", "/").split())[:200]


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
    ]
    for k in K_VALUES:
        lines.append(
            f"| Localize | File recall@{k} | {_fmt(m['localize'][f'recall@{k}'])}"
            f" | {m['localize']['n_scored']} |"
        )
    rep = m["reproduce"]
    if rep["n_attempted"]:
        lines.append(
            f"| Reproduce | Valid reproduction rate | {_fmt(rep['valid_repro_rate'])}"
            f" | {rep['n_attempted']} |"
        )
    lines += [
        "",
        f"Median candidate files per issue: {m['localize']['median_candidates']}",
    ]
    if rep["n_attempted"]:
        lines += [
            "",
            f"Reproduce: {rep['n_valid']} valid of {rep['n_attempted']} attempted"
            f" ({rep['n_submitted']} submitted a test, {rep['n_stage_errors']} stage errors)."
            f" Cost ${m['cost']['usd_total']:.4f} total,"
            f" ${m['cost']['usd_per_issue']:.4f} per issue.",
        ]
    lines += [
        "",
        "| Issue | Gold files | Candidates | Top-5 hit | Repro | Cost | Errors |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for r in results["issues"]:
        hit = r["hits"].get("@5")
        mark = "-" if hit is None else ("yes" if hit else "no")
        errs = "; ".join(f"{k}: {v}" for k, v in r["errors"].items())
        lines.append(
            f"| {r['id']} | {', '.join(r['gold_files'])} | {r['n_candidates']} | {mark}"
            f" | {_cell(repro_label(r))} | ${r['cost_usd']:.4f} | {_cell(errs)} |"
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
    sandboxes: SandboxProvider | None = None,
    extra_config: dict[str, Any] | None = None,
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
        row = run_issue(issue, solver, cache, run_dir, run_id, sandboxes)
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
            **(extra_config or {}),
        },
        "metrics": aggregate(rows),
        "issues": [r.model_dump() for r in rows],
    }
    (run_dir / "results.json").write_text(json.dumps(results, indent=2) + "\n")
    (run_dir / "summary.md").write_text(render_summary(results))
    return run_dir
