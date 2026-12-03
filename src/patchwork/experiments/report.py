"""``patchwork compare``: one markdown report over an experiment's run directories."""

from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from statistics import mean, stdev
from typing import Any

from patchwork.eval.runner import IssueResult, is_resolved
from patchwork.experiments.config import ExperimentError
from patchwork.failures import Category, FailureTag, ManualTag, effective_tag

RUN_DIR = re.compile(r"(?P<arm>.+)-(?P<rep>\d+)")


@dataclass
class RunData:
    arm: str
    rep: int
    path: Path
    results: dict[str, Any]
    rows: list[IssueResult]

    @property
    def complete(self) -> bool:
        return bool(self.results.get("complete", True))


def load_runs(exp_dir: Path) -> tuple[dict[str, Any], dict[str, list[RunData]]]:
    """(manifest, runs by arm in the planned order). Unreadable runs raise, never vanish."""
    if not exp_dir.is_dir():
        raise ExperimentError(f"{exp_dir} is not a directory; run `patchwork experiment` first.")
    manifest: dict[str, Any] = {}
    manifest_path = exp_dir / "experiment.json"
    if manifest_path.exists():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    by_arm = _scan(exp_dir)
    for arm in manifest.get("arms", []):
        if arm.get("reuse"):  # borrowed runs, shown under this experiment's own arm name
            source_name, source_arm = arm["reuse"].split("/")
            borrowed = _scan(exp_dir.parent / source_name).get(source_arm, [])
            if not borrowed:
                raise ExperimentError(f"Arm {arm['name']!r} reuses {arm['reuse']}: no runs found.")
            by_arm[arm["name"]] = [
                RunData(arm["name"], r.rep, r.path, r.results, r.rows) for r in borrowed
            ]
    if not by_arm:
        raise ExperimentError(f"No finished run directories in {exp_dir}.")
    order = [a["name"] for a in manifest.get("arms", []) if a["name"] in by_arm]
    order += sorted(set(by_arm) - set(order))
    return manifest, {arm: sorted(by_arm[arm], key=lambda r: r.rep) for arm in order}


def _scan(exp_dir: Path) -> dict[str, list[RunData]]:
    by_arm: dict[str, list[RunData]] = defaultdict(list)
    if not exp_dir.is_dir():
        return by_arm
    for child in sorted(exp_dir.iterdir()):
        m = RUN_DIR.fullmatch(child.name)
        if not (m and (child / "results.json").is_file()):
            continue
        try:
            results = json.loads((child / "results.json").read_text(encoding="utf-8"))
            rows = [IssueResult.model_validate(r) for r in results["issues"]]
        except (OSError, ValueError, KeyError) as exc:
            raise ExperimentError(f"{child / 'results.json'} is unreadable: {exc}") from exc
        by_arm[m["arm"]].append(RunData(m["arm"], int(m["rep"]), child, results, rows))
    return by_arm


def _spread(values: list[float | None], fmt: str, unit: str = "") -> str:
    """``mean +/- sd`` over repeats, ignoring runs where the metric is undefined."""
    vals = [v for v in values if v is not None]
    if not vals:
        return "n/a"
    text = f"{unit}{mean(vals):{fmt}}"
    if len(vals) < 2:
        return f"{text} (1 run)"
    return f"{text} ± {unit}{stdev(vals):{fmt}}"


def _pct(v: float | None) -> str:
    return "n/a" if v is None else f"{v:.1%}"


def _is_judged(r: IssueResult) -> bool:
    return bool(r.solved and r.resolution and r.resolution.evaluable)


def _rate(rows: list[IssueResult]) -> tuple[float | None, int]:
    judged = [r for r in rows if _is_judged(r)]
    return (sum(is_resolved(r) for r in judged) / len(judged) if judged else None), len(judged)


def cost_by_model(runs: list[RunData]) -> dict[str, float]:
    """Dollars per concrete model, summed from the ``llm_call`` events of finished issues."""
    totals: Counter[str] = Counter()
    for run in runs:
        for row in run.rows:
            trace = run.path / "traces" / f"{row.id}.jsonl"
            if not trace.is_file():
                continue
            for line in trace.read_text(encoding="utf-8").splitlines():
                try:
                    ev = json.loads(line)
                except ValueError:
                    continue
                if ev.get("kind") == "llm_call" and ev.get("cost_usd") is not None:
                    totals[ev.get("model") or "unknown"] += ev["cost_usd"]
    return dict(totals)


def tags_for(
    runs: list[RunData], manual: list[ManualTag]
) -> list[tuple[IssueResult, FailureTag | None]]:
    return [
        (row, None if is_resolved(row) else effective_tag(row, run.arm, run.rep, manual))
        for run in runs
        for row in run.rows
    ]


def build_report(
    exp_dir: Path,
    *,
    manual: list[ManualTag] | None = None,
    cutoffs: list[date] | None = None,
) -> str:
    manual = manual or []
    manifest, by_arm = load_runs(exp_dir)
    name = manifest.get("name", exp_dir.name)
    n_issues = len(manifest.get("issues", []))
    lines = [f"# Experiment `{name}`", ""]
    if manifest.get("question"):
        lines += [f"**Question:** {manifest['question']}", ""]
    split = manifest.get("split", "?")
    lines += [
        f"Split `{split}` · {n_issues or '?'} issues per run · "
        + (
            f"issues opened on or after {manifest['created_after']} · "
            if manifest.get("created_after")
            else ""
        )
        + "repeats: "
        + ", ".join(f"{a}={len(r)}" for a, r in by_arm.items()),
        "",
    ]
    partial = [f"{r.arm}-{r.rep}" for runs in by_arm.values() for r in runs if not r.complete]
    if partial:
        lines += [
            f"WARNING: unfinished runs (stopped early or interrupted): {', '.join(partial)}. "
            "Their numbers cover only the issues they reached.",
            "",
        ]

    lines += [
        "## Results",
        "",
        "Mean ± sample standard deviation across repeats. Rates are over issues the evaluator "
        "could judge.",
        "",
        "| Arm | Runs | Resolution rate | Cost per issue | Cost per resolved | "
        "Escalation precision | Escalation rate | Unjudged |",
        "| --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for arm, runs in by_arm.items():
        ms = [r.results["metrics"] for r in runs]
        unjudged = sum(m["fix"]["n_unevaluable"] for m in ms)
        lines.append(
            f"| {arm} | {len(runs)} "
            f"| {_spread([m['fix']['resolution_rate'] for m in ms], '.1%')} "
            f"| {_spread([m['cost']['usd_per_issue'] for m in ms], '.3f', '$')} "
            f"| {_spread([m['cost']['usd_per_resolved'] for m in ms], '.3f', '$')} "
            f"| {_spread([m['escalate']['escalation_precision'] for m in ms], '.1%')} "
            f"| {_spread([m['escalate']['escalation_rate'] for m in ms], '.1%')} "
            f"| {unjudged} |"
        )
    lines += [
        "",
        "Escalation precision is an upper bound: it only counts an escalation as wrong when the "
        "agent already held a resolving patch (ADR 0011).",
        "",
        "| Run | Resolved | Judged | Patches | Escalations | Cost | Complete |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for arm, runs in by_arm.items():
        for r in runs:
            m = r.results["metrics"]
            judged = sum(_is_judged(x) for x in r.rows)
            lines.append(
                f"| {arm}-{r.rep} | {m['fix']['n_resolved']} | {judged} | {m['fix']['n_patches']}"
                f" | {m['escalate']['n_escalations']} | ${m['cost']['usd_total']:.3f}"
                f" | {'yes' if r.complete else 'no'} |"
            )

    lines += _failure_section(by_arm, manual)
    lines += _model_cost_section(by_arm)
    if cutoffs:
        lines += _cutoff_section(by_arm, cutoffs)
    return "\n".join(lines) + "\n"


def _failure_section(by_arm: dict[str, list[RunData]], manual: list[ManualTag]) -> list[str]:
    counts: dict[str, Counter[str]] = {}
    manual_counts: dict[str, Counter[str]] = {}
    for arm, runs in by_arm.items():
        counts[arm], manual_counts[arm] = Counter(), Counter()
        for _, tag in tags_for(runs, manual):
            if tag is not None:
                counts[arm][tag.category.value] += 1
                if tag.source == "manual":
                    manual_counts[arm][tag.category.value] += 1
    n_manual = sum(sum(c.values()) for c in manual_counts.values())
    lines = [
        "",
        "## Failure mix",
        "",
        "Unresolved runs, all repeats pooled. Categories are **suggested** by heuristics "
        f"(ADR 0015) unless marked manual; {n_manual} run(s) carry a manual tag from "
        "`failures.toml`, which overrides the suggestion.",
        "",
        "| Category | " + " | ".join(by_arm) + " |",
        "| --- |" + " --- |" * len(by_arm),
    ]
    for cat in Category:
        if not any(counts[a][cat.value] for a in by_arm):
            continue
        cells = []
        for arm in by_arm:
            n, nm = counts[arm][cat.value], manual_counts[arm][cat.value]
            cells.append(f"{n} ({nm} manual)" if nm else str(n))
        lines.append(f"| {cat.value} | " + " | ".join(cells) + " |")
    if not any(counts[a] for a in by_arm):
        lines.append("| (no unresolved runs) |" + " |" * len(by_arm))
    return lines


def _model_cost_section(by_arm: dict[str, list[RunData]]) -> list[str]:
    per_arm = {arm: cost_by_model(runs) for arm, runs in by_arm.items()}
    models = sorted({m for c in per_arm.values() for m in c})
    if not models:
        return []
    lines = [
        "",
        "## Cost by model",
        "",
        "Dollars summed over all repeats, from the traces.",
        "",
        "| Arm | " + " | ".join(models) + " | Total |",
        "| --- |" + " --- |" * (len(models) + 1),
    ]
    for arm, costs in per_arm.items():
        cells = [f"${costs.get(m, 0.0):.3f}" for m in models]
        lines.append(f"| {arm} | " + " | ".join(cells) + f" | ${sum(costs.values()):.3f} |")
    return lines


def _cutoff_section(by_arm: dict[str, list[RunData]], cutoffs: list[date]) -> list[str]:
    lines = [
        "",
        "## By issue creation date",
        "",
        "Resolution rate on issues opened before and on/after each cutoff, repeats pooled. "
        "Reported so a reader can judge contamination; it takes no position on it (ADR 0016).",
        "",
        "| Cutoff | Arm | Before: rate (n) | On/after: rate (n) |",
        "| --- | --- | --- | --- |",
    ]
    for cutoff in sorted(cutoffs):
        for arm, runs in by_arm.items():
            rows = [r for run in runs for r in run.rows]
            dated = [r for r in rows if r.created_at is not None]
            before = [r for r in dated if r.created_at.date() < cutoff]
            after = [r for r in dated if r.created_at.date() >= cutoff]
            (rb, nb), (ra, na) = _rate(before), _rate(after)
            lines.append(f"| {cutoff} | {arm} | {_pct(rb)} ({nb}) | {_pct(ra)} ({na}) |")
        undated = sum(r.created_at is None for run in by_arm.values() for x in run for r in x.rows)
        if undated:
            lines.append(f"| {cutoff} | (no creation date) | {undated} runs excluded | |")
    return lines
