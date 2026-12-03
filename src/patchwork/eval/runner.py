"""Runs a solver over dataset issues and writes ``results.json`` plus per-issue traces."""

from __future__ import annotations

import hashlib
import json
import subprocess
import time
from collections import Counter
from collections.abc import Callable, Collection
from datetime import UTC, date, datetime
from pathlib import Path
from statistics import median
from typing import Any

from pydantic import BaseModel

from patchwork.dataset.schema import Issue
from patchwork.escalation import Escalation, Evidence, Outcome
from patchwork.eval.metrics import hit_at_k, mean
from patchwork.eval.repro_check import ReproCheck, check_reproduction
from patchwork.eval.resolution import Resolution, evaluate_patch
from patchwork.eval.solver import Reproducer, Resolver, RunContext, Solver, Task
from patchwork.failures import FailureTag, count_categories, suggest_failure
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
    created_at: datetime | None = None  # when the issue was opened (contamination breakdowns)
    gold_files: list[str]
    ranked_files: list[str] = []
    n_candidates: int | None = None  # files the solver ranked; recall@k is trivial if <= k
    hits: dict[str, bool] = {}
    errors: dict[str, str] = {}
    reproduce_attempted: bool = False
    reproduction: ReproductionResult | None = None
    repro_check: ReproCheck | None = None
    solved: bool = False  # the solver was run end to end (``Resolver``), not just reproduce
    outcome: Outcome | None = None  # a patch or an escalation; exactly one when ``solved``
    resolution: Resolution | None = None  # the evaluator's verdict on the patch (or partial patch)
    steps: int = 0
    solve_s: float = 0.0  # wall-clock seconds the solver used, as the budget measured it
    tokens_in: int = 0
    tokens_out: int = 0
    cost_usd: float = 0.0
    duration_s: float = 0.0
    failure: FailureTag | None = None  # a suggested category for a run that did not resolve


def select_issues(
    issues: list[Issue],
    split: str,
    limit: int | None,
    *,
    ids: Collection[str] | None = None,
    created_after: date | None = None,
) -> list[Issue]:
    """Filter by split (and optionally ids or creation date), then take a deterministic
    pseudo-random sample spread across repos.

    ``created_after`` keeps issues opened on or after that day; it is a neutral filter and
    takes no position on contamination (ADR 0016).
    """
    pool = [i for i in issues if split == "all" or i.split == split]
    if ids:
        pool = [i for i in pool if i.id in ids]
    if created_after is not None:
        pool = [i for i in pool if i.created_at.date() >= created_after]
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
        created_at=issue.created_at,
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
        if sandboxes is not None and repo_path is not None:
            if isinstance(solver, Resolver):
                _solve_and_evaluate(issue, task, solver, repo_path, sandboxes, ctx, row)
            elif isinstance(solver, Reproducer):
                _reproduce_and_check(issue, task, solver, repo_path, sandboxes, ctx, row)
    row.duration_s = round(time.perf_counter() - start, 3)
    try:
        row.failure = suggest_failure(row)
    except Exception as exc:  # a tagging bug must not abort a run that already cost money
        row.errors["failure_tag"] = f"{type(exc).__name__}: {exc}"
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
    _check_reproduction(issue, row.reproduction, repo_path, sandboxes, ctx, row)


def _check_reproduction(
    issue: Issue,
    reproduction: ReproductionResult | None,
    repo_path: Path,
    sandboxes: SandboxProvider,
    ctx: RunContext,
    row: IssueResult,
) -> None:
    if reproduction is None:
        return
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


def _solve_and_evaluate(
    issue: Issue,
    task: Task,
    solver: Resolver,
    repo_path: Path,
    sandboxes: SandboxProvider,
    ctx: RunContext,
    row: IssueResult,
) -> None:
    """Run the solver end to end, then judge the result with ground truth.

    Every run ends as exactly one of a patch or an escalation: a solver that raises anyway is
    turned into a ``stage_error`` escalation here. Nothing in this function can crash the run.
    """
    row.solved = True
    budget = solver.make_budget()

    def attempt() -> Outcome:
        with sandboxes.open(issue.repo, issue.base_commit, repo_path) as sandbox:
            return solver.solve(
                task,
                sandbox,
                lambda: sandboxes.open(issue.repo, issue.base_commit, repo_path),
                ctx,
                budget,
            )

    try:
        outcome = _run_stage("solve", ctx, attempt)
    except Exception as exc:
        row.errors["solve"] = f"{type(exc).__name__}: {exc}"
        escalation = Escalation(
            reason="stage_error",
            summary=f"The solver failed with an unexpected error: {type(exc).__name__}: {exc}",
            evidence=Evidence(stage=ctx.stage, cost=budget.snapshot()),
        )
        ctx.trace.emit("escalate", "escalation", result=escalation.model_dump())
        outcome = Outcome(kind="escalation", escalation=escalation)
    row.outcome = outcome
    if outcome.escalation and outcome.escalation.reason == "stage_error":
        row.errors.setdefault("solve", outcome.escalation.summary)
    row.reproduction = outcome.reproduction
    row.reproduce_attempted = outcome.mode == "reproduce_first"
    row.steps = budget.steps
    row.solve_s = round(budget.elapsed, 3)
    row.tokens_in += budget.usage.tokens_in
    row.tokens_out += budget.usage.tokens_out
    row.cost_usd += budget.usage.cost_usd
    ctx.trace.emit("solve", "result", result={"kind": outcome.kind, "budget": budget.snapshot()})

    _check_reproduction(issue, outcome.reproduction, repo_path, sandboxes, ctx, row)

    if outcome.patch is not None:
        diff, files, test_path = (
            outcome.patch.diff,
            outcome.patch.test_files,
            outcome.patch.test_path,
        )
    else:
        assert outcome.escalation is not None
        diff = outcome.escalation.evidence.partial_patch
        repro = outcome.reproduction
        files, test_path = (repro.files, repro.test_path) if repro else ({}, None)
    try:
        row.resolution = _run_stage(
            "evaluate",
            ctx,
            lambda: evaluate_patch(
                diff, issue, repo_path, sandboxes, test_files=files, test_path=test_path
            ),
        )
        ctx.trace.emit("evaluate", "result", result=row.resolution.model_dump())
    except Exception as exc:
        row.errors["evaluate"] = f"{type(exc).__name__}: {exc}"


def aggregate(rows: list[IssueResult]) -> dict[str, Any]:
    localized = [r for r in rows if r.hits]
    attempted = [r for r in rows if r.reproduce_attempted]
    valid = {r.id for r in attempted if r.repro_check and r.repro_check.valid}
    cost = sum(r.cost_usd for r in rows)
    solved = [r for r in rows if r.solved]
    n_resolved = sum(is_resolved(r) for r in rows)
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
        **_fix_and_escalate_metrics(rows),
        "cost": {
            "usd_total": round(cost, 6),
            "usd_per_issue": round(cost / len(rows), 6) if rows else 0.0,
            "usd_per_resolved": round(cost / n_resolved, 6) if n_resolved else None,
            "steps_per_issue": mean(r.steps for r in solved),
            "seconds_per_issue": mean(r.solve_s for r in solved),
            "tokens_in": sum(r.tokens_in for r in rows),
            "tokens_out": sum(r.tokens_out for r in rows),
        },
        # Suggested by heuristics (ADR 0015); manual tags are applied by ``patchwork compare``.
        "failures": count_categories([r.failure for r in rows]),
    }


def is_resolved(r: IssueResult) -> bool:
    """A shipped patch the evaluator judged resolving."""
    return bool(r.outcome and r.outcome.kind == "patch" and r.resolution and r.resolution.resolved)


def is_precise_escalation(r: IssueResult) -> bool | None:
    """Whether an escalation was warranted: ``None`` if the evaluator could not tell.

    Precise means the agent truly could not have succeeded, operationally: the working tree
    it escalated from did not already hold a patch that resolves the issue (ADR 0011).
    """
    if not (r.outcome and r.outcome.kind == "escalation" and r.resolution):
        return None
    if r.outcome.escalation and r.outcome.escalation.reason == "stage_error":
        return None  # an infrastructure failure says nothing about whether escalating was right
    return not r.resolution.resolved if r.resolution.evaluable else None


def _fix_and_escalate_metrics(rows: list[IssueResult]) -> dict[str, Any]:
    solved = [r for r in rows if r.solved]
    patches = [r for r in solved if r.outcome and r.outcome.kind == "patch"]
    escalations = [r for r in solved if r.outcome and r.outcome.kind == "escalation"]
    judged = [r for r in solved if r.resolution and r.resolution.evaluable]
    judged_patches = [r for r in patches if r in judged]
    judged_esc = [r for r in escalations if is_precise_escalation(r) is not None]
    precise = [r for r in judged_esc if is_precise_escalation(r)]
    reasons = Counter(
        r.outcome.escalation.reason
        for r in escalations
        if r.outcome and r.outcome.escalation is not None
    )
    resolved = [r for r in judged if is_resolved(r)]
    return {
        "fix": {
            "resolution_rate": mean(is_resolved(r) for r in judged) if solved else None,
            "patch_precision": mean(is_resolved(r) for r in judged_patches)
            if judged_patches
            else None,
            "n_attempted": len(solved),
            "n_patches": len(patches),
            "n_resolved": len(resolved),
            "n_unevaluable": len(solved) - len(judged),
            "n_evaluator_errors": sum("evaluate" in r.errors for r in solved),
        },
        "escalate": {
            "escalation_rate": len(escalations) / len(solved) if solved else None,
            "escalation_precision": len(precise) / len(judged_esc) if judged_esc else None,
            "n_escalations": len(escalations),
            "n_precise": len(precise),
            "n_unevaluable": len(escalations) - len(judged_esc),
            "by_reason": dict(sorted(reasons.items())),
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


def outcome_label(row: dict[str, Any]) -> str:
    """One-line verdict for a results row: what the run ended as, and whether it was right."""
    out, res = row.get("outcome"), row.get("resolution")
    if not out:
        return "-"
    if out["kind"] == "patch":
        if not res or not res["evaluable"]:
            return "patch (not evaluated)"
        return "resolved" if res["resolved"] else f"patch, unresolved: {res['reason']}"
    reason = out["escalation"]["reason"]
    if not res or not res["evaluable"]:
        return f"escalated: {reason} (precision unknown)"
    verdict = "imprecise: a resolving patch was in hand" if res["resolved"] else "precise"
    return f"escalated: {reason} ({verdict})"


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
        *(
            [
                f"STOPPED EARLY ({cfg['stopped']['reason']}): {cfg['stopped']['completed']} of"
                f" {cfg['stopped']['planned']} planned issues finished.",
                "",
            ]
            if cfg.get("stopped")
            else []
        ),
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
    fx, esc = m["fix"], m["escalate"]
    if fx["n_attempted"]:
        lines += [
            f"| Fix | Resolution rate | {_fmt(fx['resolution_rate'])} | {fx['n_attempted']} |",
            f"| Fix | Patch precision (resolved / patches) | {_fmt(fx['patch_precision'])}"
            f" | {fx['n_patches']} |",
            f"| Escalate | Escalation rate | {_fmt(esc['escalation_rate'])}"
            f" | {fx['n_attempted']} |",
            f"| Escalate | Escalation precision | {_fmt(esc['escalation_precision'])}"
            f" | {esc['n_escalations'] - esc['n_unevaluable']} |",
        ]
    lines += [
        "",
        f"Median candidate files per issue: {m['localize']['median_candidates']}",
    ]
    if fx["n_attempted"]:
        reasons = ", ".join(f"{k}={v}" for k, v in esc["by_reason"].items()) or "none"
        per = m["cost"]
        resolved_cost = (
            f"${per['usd_per_resolved']:.4f}" if per["usd_per_resolved"] is not None else "n/a"
        )
        lines += [
            "",
            f"Fix: {fx['n_resolved']} resolved, {fx['n_patches']} patches,"
            f" {esc['n_escalations']} escalations ({reasons}),"
            f" {fx['n_unevaluable']} runs the evaluator could not judge."
            f" Cost per resolved issue {resolved_cost}; steps per issue"
            f" {per['steps_per_issue']:.1f}; solver seconds per issue"
            f" {per['seconds_per_issue']:.0f}.",
            "",
            *(
                [
                    f"WARNING: the evaluator crashed on {fx['n_evaluator_errors']} run(s); they are"
                    " excluded from the rates above.",
                    "",
                ]
                if fx["n_evaluator_errors"]
                else []
            ),
            "Escalation precision is an upper bound: it only counts an escalation as wrong when"
            " the agent already held a resolving patch (ADR 0011).",
        ]
    mix = {k: v for k, v in m.get("failures", {}).items() if v}
    if mix:
        lines += [
            "",
            "Failure mix (suggested by heuristics, ADR 0015): "
            + ", ".join(f"{k}={v}" for k, v in mix.items())
            + ".",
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
        "| Issue | Gold files | Candidates | Top-5 hit | Repro | Outcome | Steps | Cost | Errors |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for r in results["issues"]:
        hit = r["hits"].get("@5")
        mark = "-" if hit is None else ("yes" if hit else "no")
        errs = "; ".join(f"{k}: {v}" for k, v in r["errors"].items())
        lines.append(
            f"| {r['id']} | {', '.join(r['gold_files'])} | {r['n_candidates']} | {mark}"
            f" | {_cell(repro_label(r))} | {_cell(outcome_label(r))} | {r.get('steps', 0)}"
            f" | ${r['cost_usd']:.4f} | {_cell(errs)} |"
        )
    return "\n".join(lines) + "\n"


ROWS_FILE = "rows.jsonl"


def load_finished_rows(run_dir: Path) -> list[IssueResult]:
    """Rows a previous, interrupted run already finished (one JSON object per line).

    A torn last line, from a kill mid-write, is dropped; that issue is simply run again.
    """
    path = run_dir / ROWS_FILE
    if not path.exists():
        return []
    rows: list[IssueResult] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            rows.append(IssueResult.model_validate_json(line))
        except ValueError:
            continue
    return rows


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
    ids: Collection[str] | None = None,
    created_after: date | None = None,
    resume: bool = False,
    stop_reason: Callable[[], str | None] | None = None,
) -> Path:
    """Run ``solver`` over the selected issues and write the run directory.

    Each finished issue is appended to ``rows.jsonl`` at once. With ``resume=True`` and an
    existing ``run_id``, issues already in that file are skipped, so an interrupted paid run
    continues instead of starting (and billing) over. ``stop_reason`` is polled before every
    issue; a non-``None`` answer ends the run cleanly, recorded as ``config.stopped`` in a
    results file whose ``complete`` is false.
    """
    selected = select_issues(issues, split, limit, ids=ids, created_after=created_after)
    started_at = datetime.now(UTC)
    if run_id is None:
        stem = f"{started_at:%Y%m%d-%H%M%S}-{solver.name}"
        run_id, n = stem, 1
        while (runs_root / run_id).exists():  # two runs started in the same second
            n += 1
            run_id = f"{stem}-{n}"
    run_dir = runs_root / run_id
    rows: list[IssueResult] = []
    if resume and run_dir.exists():
        rows = load_finished_rows(run_dir)
        # rewrite the file without a torn tail so later appends start on a fresh line
        tmp = run_dir / (ROWS_FILE + ".tmp")
        tmp.write_text("".join(r.model_dump_json() + "\n" for r in rows), encoding="utf-8")
        tmp.replace(run_dir / ROWS_FILE)  # atomic: a kill here cannot truncate paid rows
    else:
        run_dir.mkdir(parents=True, exist_ok=False)
    done = {r.id for r in rows}
    stopped: dict[str, Any] | None = None
    for issue in selected:
        if issue.id in done:
            continue
        if stop_reason and (reason := stop_reason()) is not None:
            stopped = {"reason": reason, "completed": len(rows), "planned": len(selected)}
            break
        # a half-written trace from an interrupted attempt would otherwise get appended to
        (run_dir / "traces" / f"{issue.id}.jsonl").unlink(missing_ok=True)
        row = run_issue(issue, solver, cache, run_dir, run_id, sandboxes)
        rows.append(row)
        with (run_dir / ROWS_FILE).open("a", encoding="utf-8") as fh:
            fh.write(row.model_dump_json() + "\n")
        if on_issue:
            on_issue(row)
    results = {
        "run_id": run_id,
        "complete": stopped is None,
        "config": {
            "solver": solver.name,
            "split": split,
            "limit": limit,
            "ids": sorted(ids) if ids else None,
            "created_after": created_after.isoformat() if created_after else None,
            "git_sha": _git_sha(),
            "started_at": started_at.isoformat(timespec="seconds"),
            "stopped": stopped,
            **(extra_config or {}),
        },
        "metrics": aggregate(rows),
        "issues": [r.model_dump(mode="json") for r in rows],
    }
    (run_dir / "results.json").write_text(json.dumps(results, indent=2) + "\n")
    (run_dir / "summary.md").write_text(render_summary(results))
    return run_dir
