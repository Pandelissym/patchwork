"""Run every arm of an experiment over the same issues, N times, resumably (ADR 0015).

Layout: ``<out>/<experiment>/<arm>-<rep>/`` is an ordinary run directory, written by
``run_eval``. Next to them: ``experiment.json`` (what was planned, to refuse a resume under
different settings) and ``spend.json`` (dollars billed so far, across sessions).

Repeats are interleaved (arm A rep 0, arm B rep 0, arm A rep 1, ...), so a run stopped by the
spending guard still leaves every arm with the same number of repeats where possible.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

from patchwork.dataset.schema import Issue
from patchwork.eval import FsmSolver, LoopSolver, run_eval
from patchwork.eval.runner import IssueResult, select_issues
from patchwork.eval.solver import Solver
from patchwork.experiments.config import Arm, Experiment, ExperimentError, Plan, plan
from patchwork.llm import CachingLLM, LLMClient, MeteredLLM, RoutingLLM
from patchwork.repo import RepoCache
from patchwork.sandbox import SandboxProvider

SolverFactory = Callable[[Arm, Experiment, LLMClient], Solver]


def default_solver(arm: Arm, exp: Experiment, llm: LLMClient) -> Solver:
    cls = FsmSolver if arm.solver == "agent-fsm" else LoopSolver
    b = exp.arm_budget(arm)
    return cls(
        llm,
        model=arm.model,
        reproduce_model=arm.reproduce_model,
        mode=arm.mode.replace("-", "_"),
        max_steps=b.steps,
        max_cost_usd=b.usd,
        max_tokens=b.tokens,
        max_seconds=b.seconds,
        max_repro_attempts=arm.repro_attempts,
    )


@dataclass
class ExperimentRun:
    out_dir: Path
    plan: Plan
    ran: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    stopped: str | None = None  # why the experiment ended early, if it did
    spent_usd: float = 0.0  # billed so far for this experiment, across sessions


def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        raise ExperimentError(f"{path} is unreadable ({exc}); fix or remove it") from exc
    return data if isinstance(data, dict) else None


def read_spend(out_dir: Path) -> float:
    return float((_read_json(out_dir / "spend.json") or {}).get("usd", 0.0))


def _write_json(path: Path, data: dict[str, Any]) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def _manifest(
    exp: Experiment, selected: list[Issue], split: str, created_after: date | None
) -> dict[str, Any]:
    return {
        "name": exp.name,
        "question": exp.question,
        "split": split,
        "created_after": created_after.isoformat() if created_after else None,
        "issues": [i.id for i in selected],
        "arms": [
            a.model_dump(mode="json") | {"budget": exp.arm_budget(a).model_dump()} for a in exp.arms
        ],
        "models": exp.models,
    }


def _arm_record(manifest: dict[str, Any], name: str) -> dict[str, Any] | None:
    return next((a for a in manifest.get("arms", []) if a["name"] == name), None)


def _check_reuse(
    exp: Experiment, arm: Arm, out_root: Path, manifest: dict[str, Any], repeats: int
) -> None:
    """Reusing another experiment's runs is only sound if nothing differs but the label."""
    source_name, source_arm = (arm.reuse or "").split("/")
    source = _read_json(out_root / source_name / "experiment.json")
    if source is None:
        raise ExperimentError(
            f"Arm {arm.name!r} reuses {arm.reuse}, which has not been run yet; "
            f"run `patchwork experiment experiments/{source_name}.toml` first."
        )
    theirs = _arm_record(source, source_arm)
    if theirs is None:
        raise ExperimentError(f"{source_name} has no arm {source_arm!r} to reuse.")
    ours = _arm_record(manifest, arm.name) or {}
    ignore = {"name", "reuse"}
    differs = [k for k in ours if k not in ignore and ours[k] != theirs.get(k)]

    def concrete(record: dict[str, Any], models: dict[str, str]) -> list[str | None]:
        return [
            models.get(m, m) if m else None for m in (record["model"], record["reproduce_model"])
        ]

    if concrete(ours, manifest["models"]) != concrete(theirs, source.get("models", {})):
        differs.append("resolved models")
    if differs:
        raise ExperimentError(
            f"Arm {arm.name!r} cannot reuse {arm.reuse}: settings differ ({', '.join(differs)})."
        )
    if int(source.get("repeats", 0)) < repeats:
        raise ExperimentError(
            f"Arm {arm.name!r} cannot reuse {arm.reuse}: it ran {source.get('repeats')} repeat(s), "
            f"{repeats} needed."
        )
    for key in ("issues", "split", "created_after"):
        if source.get(key) != manifest[key]:
            raise ExperimentError(
                f"Arm {arm.name!r} cannot reuse {arm.reuse}: it ran on different {key}."
            )


def run_experiment(
    exp: Experiment,
    issues: list[Issue],
    repo_cache: RepoCache,
    base_llm: LLMClient,
    sandboxes: SandboxProvider | None,
    out_root: Path,
    llm_cache_dir: Path,
    *,
    split: str | None = None,
    repeats: int | None = None,
    limit: int | None = None,
    created_after: date | None = None,
    ids: list[str] | None = None,
    milestone: bool = False,
    max_total_usd: float | None = None,
    on_issue: Callable[[str, IssueResult], None] | None = None,
    make_solver: SolverFactory = default_solver,
) -> ExperimentRun:
    split = split or exp.split
    repeats = repeats or exp.repeats
    if split not in ("dev", "test"):
        raise ExperimentError("An experiment runs on the dev or the test split, not both.")
    if split == "test" and not milestone:
        raise ExperimentError("The test split is held out; it needs --milestone.")
    limit = limit if limit is not None else exp.limit
    selected = select_issues(issues, split, limit, ids=ids, created_after=created_after)
    if not selected:
        raise ExperimentError("No issues match the split and filters.")

    out_dir = out_root / exp.name
    out_dir.mkdir(parents=True, exist_ok=True)
    manifest = _manifest(exp, selected, split, created_after)
    previous = _read_json(out_dir / "experiment.json")
    if previous is not None and any(
        previous.get(k) != manifest[k] for k in manifest if k != "question"
    ):
        raise ExperimentError(
            f"{out_dir} was started with different arms, issues or models. Resuming would mix "
            "incomparable runs; use another experiment name or choose a new --out."
        )
    for arm in exp.arms:
        if arm.reuse:
            _check_reuse(exp, arm, out_root, manifest, repeats)
    _write_json(out_dir / "experiment.json", manifest | {"repeats": repeats})

    prior = read_spend(out_dir)
    # persisted after every paid call, so a kill mid-issue cannot lose billed dollars
    meter = MeteredLLM(
        base_llm,
        on_call=lambda total: _write_json(out_dir / "spend.json", {"usd": round(prior + total, 6)}),
    )
    result = ExperimentRun(out_dir, plan(exp, len(selected), repeats), spent_usd=prior)

    def spent() -> float:
        return prior + meter.total_usd

    for rep in range(repeats):
        for arm in exp.arms:
            if arm.reuse:
                continue
            run_id = f"{arm.name}-{rep}"
            existing = _read_json(out_dir / run_id / "results.json")
            if existing and existing.get("complete"):
                result.skipped.append(run_id)
                continue
            cap = exp.arm_budget(arm).usd

            def stop_reason(cap: float = cap) -> str | None:
                if max_total_usd is not None and spent() + cap > max_total_usd:
                    return (
                        f"spending guard: ${spent():.2f} billed plus up to ${cap:.2f} for the "
                        f"next issue would pass --max-total-usd ${max_total_usd:.2f}"
                    )
                return None

            # Routing outside the cache, so cache keys carry real model ids; the salt keeps the
            # repeats independent samples instead of replays of each other.
            cached = CachingLLM(meter, llm_cache_dir, salt=f"{exp.name}/{run_id}")
            llm = RoutingLLM(cached, exp.models)
            solver = make_solver(arm, exp, llm)

            def issue_done(row: IssueResult, run_id: str = run_id) -> None:
                _write_json(out_dir / "spend.json", {"usd": round(spent(), 6)})
                if on_issue:
                    on_issue(run_id, row)

            run_dir = run_eval(
                selected,
                solver,
                repo_cache,
                out_dir,
                split=split,
                run_id=run_id,
                sandboxes=sandboxes,
                on_issue=issue_done,
                resume=True,
                stop_reason=stop_reason,
                extra_config={
                    "experiment": exp.name,
                    "arm": arm.name,
                    "rep": rep,
                    "model": arm.model,
                    "reproduce_model": arm.reproduce_model,
                    "mode": arm.mode,
                    "models": exp.models,
                    "budget": exp.arm_budget(arm).model_dump(),
                },
            )
            result.ran.append(run_id)
            result.spent_usd = spent()
            done = _read_json(run_dir / "results.json") or {}
            if not done.get("complete"):
                result.stopped = (done.get("config", {}).get("stopped") or {}).get("reason")
                _write_json(out_dir / "spend.json", {"usd": round(spent(), 6)})
                return result
    _write_json(out_dir / "spend.json", {"usd": round(spent(), 6)})
    return result
