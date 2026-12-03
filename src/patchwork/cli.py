"""``patchwork`` command-line entry point."""

from __future__ import annotations

import argparse
import json
import sys
import tomllib
from datetime import UTC, date, datetime
from pathlib import Path

from patchwork.dataset import assign_split, load_issues, read_issues, write_issues
from patchwork.repo import RepoCache

DEFAULT_DATA = Path("data")
DEFAULT_CACHE = Path(".cache")
DEFAULT_RUNS = Path("runs")
DEFAULT_EXPERIMENTS = Path("experiments")


def _load_repo_config(data_dir: Path) -> dict[str, dict]:
    with (data_dir / "repos.toml").open("rb") as fh:
        return {r["name"]: r for r in tomllib.load(fh)["repo"]}


def cmd_mine(args: argparse.Namespace) -> int:
    from patchwork.dataset.github import GitHubClient
    from patchwork.dataset.mine import mine_repo

    config = _load_repo_config(args.data)
    names = list(config) if args.repo == ["all"] else args.repo
    unknown = [n for n in names if n not in config]
    if unknown:
        print(f"Not in {args.data / 'repos.toml'}: {', '.join(unknown)}", file=sys.stderr)
        return 2
    client, cache = GitHubClient(), RepoCache(args.cache)
    try:
        for name in names:
            since = datetime.fromisoformat(args.since or config[name]["since"]).replace(tzinfo=UTC)
            report = mine_repo(client, cache, name, since)
            write_issues(args.data / "issues" / f"{name.replace('/', '__')}.jsonl", report.kept)
            rejected = ", ".join(f"{k}={v}" for k, v in report.rejected.most_common())
            print(f"{name}: kept {len(report.kept)} | rejected {rejected or 'none'}")
    finally:
        client.close()
    return 0


def cmd_split(args: argparse.Namespace) -> int:
    issues_dir = args.data / "issues"
    for path in sorted(issues_dir.glob("*.jsonl")):
        issues = read_issues(path)
        for issue in issues:
            issue.split = assign_split(issue.id)
        write_issues(path, issues)
    issues = load_issues(issues_dir)
    by_repo: dict[str, dict[str, int]] = {}
    for i in issues:
        by_repo.setdefault(i.repo, {"dev": 0, "test": 0})[i.split] += 1
    for repo, counts in sorted(by_repo.items()):
        print(f"{repo}: dev {counts['dev']} · test {counts['test']}")
    print(f"total: {len(issues)}")
    return 0


class SetupError(Exception):
    """The requested run can't start; the message tells the user what to fix."""


def build_agent(args: argparse.Namespace):
    """The LLM-backed solver plus the Docker provider it needs. Credentials come from the env."""
    from patchwork.eval import AgentSolver, FsmSolver, LoopSolver
    from patchwork.llm import AnthropicClient
    from patchwork.sandbox import DockerSandboxProvider, docker_available

    try:
        llm = AnthropicClient.from_env()
    except ValueError as exc:
        raise SetupError(f"{exc}. The agent solver calls the Anthropic API.") from exc
    from patchwork.llm import LLMError
    from patchwork.llm.anthropic import lookup_price

    try:
        lookup_price(args.model)
    except LLMError as exc:
        raise SetupError(str(exc)) from exc
    if not docker_available():
        raise SetupError("The Docker daemon is not reachable; the agent solver runs in Docker.")
    if args.solver == "agent":
        solver = AgentSolver(
            llm, model=args.model, max_steps=args.max_steps, max_cost_usd=args.max_cost
        )
    else:
        cls = FsmSolver if args.solver == "agent-fsm" else LoopSolver
        solver = cls(
            llm,
            model=args.model,
            mode=args.mode.replace("-", "_"),
            max_steps=args.budget_steps,
            max_cost_usd=args.budget_usd,
            max_tokens=args.budget_tokens,
            max_seconds=args.budget_seconds,
            max_repro_attempts=args.repro_attempts,
        )
    return solver, DockerSandboxProvider()


CONTROL_SOLVERS = ("oracle", "noop", "noop-empty")


def build_control(name: str, issues):
    """The evaluator-side control solvers (ADR 0014). They read ground truth; never agents."""
    from patchwork.eval import NoopSolver, OracleSolver

    if name == "oracle":
        return OracleSolver(issues)
    return NoopSolver(issues, empty=name == "noop-empty")


AGENT_SOLVERS = ("agent", "agent-fsm", "agent-loop")


def _per_issue_cap(args: argparse.Namespace) -> float:
    return args.max_cost if args.solver == "agent" else args.budget_usd


def _meter_and_guard(solver, args: argparse.Namespace):
    """Wrap the solver's model client in a meter (and cache); build the spending guard.

    The guard is polled before every issue and stops the run when this issue, spending its whole
    per-issue cap, could take total spend past ``--max-total-usd``. It therefore never overshoots.
    """
    from patchwork.llm import CachingLLM, MeteredLLM

    meter = MeteredLLM(solver.llm)
    solver.llm = meter
    if args.llm_cache:
        solver.llm = CachingLLM(meter, args.llm_cache, salt=args.llm_cache_salt)
    cap = args.max_total_usd
    if cap is None:
        return solver, None

    def stop_reason() -> str | None:
        per_issue = _per_issue_cap(args)
        if meter.total_usd + per_issue > cap:
            return (
                f"spending guard: ${meter.total_usd:.2f} billed plus up to ${per_issue:.2f} for "
                f"the next issue would pass --max-total-usd ${cap:.2f}"
            )
        return None

    return solver, stop_reason


def _eval_dry_run(args: argparse.Namespace, issues) -> int:
    from patchwork.eval.runner import select_issues

    selected = select_issues(
        issues, args.split, args.limit, ids=args.ids, created_after=args.created_after
    )
    free = args.solver not in AGENT_SOLVERS
    cap = 0.0 if free else _per_issue_cap(args)
    print(f"{len(selected)} issues x 1 arm x 1 repeat = {len(selected)} issue runs")
    if free:
        print(f"Solver `{args.solver}` makes no paid model calls: $0.00.")
    else:
        print(f"Worst case if every issue spends its whole cap: ${len(selected) * cap:,.2f}")
        print(f"(${cap:.2f} per issue, from the budget; real spend is usually far lower.)")
    if args.max_total_usd is not None:
        print(
            f"Spending guard: stops cleanly before total spend would pass ${args.max_total_usd:.2f}"
        )
    print("Dry run: nothing was run.")
    return 0


def _outcome_status(row) -> str:
    out = row.outcome
    if out.kind == "patch":
        res = row.resolution
        if not res or not res.evaluable:
            verdict = "unjudged"
        else:
            verdict = "resolved" if res.resolved else "unresolved"
        return f"patch {verdict}"
    return f"escalated ({out.escalation.reason})"


def cmd_eval(args: argparse.Namespace) -> int:
    from patchwork.eval import SOLVERS, run_eval

    if args.split in ("test", "all") and not args.milestone:
        print(
            "The test split is held out for milestone runs; pass --milestone to use it.",
            file=sys.stderr,
        )
        return 2
    issues = load_issues(args.data / "issues")
    if not issues:
        print(f"No issues in {args.data / 'issues'}; run `patchwork mine` first.", file=sys.stderr)
        return 2
    if args.dry_run:
        return _eval_dry_run(args, issues)
    sandboxes, extra_config = None, {}
    if args.solver in CONTROL_SOLVERS:
        from patchwork.sandbox import DockerSandboxProvider, docker_available

        if not docker_available():
            print(
                "The Docker daemon is not reachable; the evaluator runs in Docker.", file=sys.stderr
            )
            return 2
        solver, sandboxes = build_control(args.solver, issues), DockerSandboxProvider()
    elif args.solver != "baseline":
        try:
            solver, sandboxes = build_agent(args)
        except SetupError as exc:
            print(exc, file=sys.stderr)
            return 2
        if args.solver == "agent":
            extra_config = {
                "model": args.model,
                "max_steps": args.max_steps,
                "max_cost": args.max_cost,
            }
        else:
            extra_config = {
                "model": args.model,
                "mode": args.mode,
                "budget": {
                    "steps": args.budget_steps,
                    "usd": args.budget_usd,
                    "tokens": args.budget_tokens,
                    "seconds": args.budget_seconds,
                },
                "repro_attempts": args.repro_attempts,
            }
    else:
        solver = SOLVERS[args.solver]()

    def progress(row) -> None:
        hit = row.hits.get("@5")
        status = "error" if row.errors else ("hit@5" if hit else "miss@5")
        if row.outcome:
            status = _outcome_status(row)
        elif row.repro_check:
            status += " · repro " + ("valid" if row.repro_check.valid else "invalid")
        elif row.reproduce_attempted:
            status += " · repro failed"
        cost = f", ${row.cost_usd:.3f}" if row.cost_usd else ""
        print(f"  {row.id}: {status} ({row.duration_s:.1f}s{cost})", flush=True)

    stop_reason = None
    if args.solver in AGENT_SOLVERS:
        solver, stop_reason = _meter_and_guard(solver, args)
    run_dir = run_eval(
        issues,
        solver,
        RepoCache(args.cache),
        args.runs,
        split=args.split,
        limit=args.limit,
        ids=args.ids,
        created_after=args.created_after,
        on_issue=progress,
        sandboxes=sandboxes,
        extra_config=extra_config,
        stop_reason=stop_reason,
    )
    print()
    print((run_dir / "summary.md").read_text().split("\n\n| Issue")[0])
    print(f"\nWrote {run_dir / 'results.json'}")
    return 0


def cmd_experiment(args: argparse.Namespace) -> int:
    from patchwork.eval.runner import select_issues
    from patchwork.experiments import (
        ExperimentError,
        load_experiment,
        plan,
        render_plan,
        run_experiment,
    )
    from patchwork.experiments.runner import read_spend

    try:
        exp = load_experiment(args.config)
        split = args.split or exp.split
        if split == "test" and not args.milestone:
            print(
                "The test split is held out for milestone runs; pass --milestone to use it.",
                file=sys.stderr,
            )
            return 2
        issues = load_issues(args.data / "issues")
        limit = args.limit if args.limit is not None else exp.limit
        selected = select_issues(
            issues, split, limit, ids=args.ids, created_after=args.created_after
        )
        if not selected:
            print("No issues match the split and filters.", file=sys.stderr)
            return 2
        repeats = args.repeats or exp.repeats
        out_dir = args.out / exp.name
        print(f"Experiment `{exp.name}` on the {split} split")
        print(render_plan(plan(exp, len(selected), repeats), spent_usd=read_spend(out_dir),
                          max_total_usd=args.max_total_usd))  # fmt: skip
        if args.dry_run:
            print("Dry run: nothing was run.")
            return 0
        try:
            llm, sandboxes = build_experiment_backend(exp)
        except SetupError as exc:
            print(exc, file=sys.stderr)
            return 2

        def progress(run_id: str, row) -> None:
            print(
                f"  [{run_id}] {row.id}: {_outcome_status(row)} (${row.cost_usd:.3f})", flush=True
            )

        result = run_experiment(
            exp,
            issues,
            RepoCache(args.cache),
            llm,
            sandboxes,
            args.out,
            args.llm_cache or args.cache / "llm",
            split=split,
            repeats=repeats,
            limit=limit,
            created_after=args.created_after,
            ids=args.ids,
            milestone=args.milestone,
            max_total_usd=args.max_total_usd,
            on_issue=progress,
        )
    except ExperimentError as exc:
        print(exc, file=sys.stderr)
        return 2
    print(f"\nRan {len(result.ran)} run(s), skipped {len(result.skipped)} finished.")
    print(f"Billed so far for this experiment: ${result.spent_usd:.2f}")
    if result.stopped:
        print(f"STOPPED EARLY: {result.stopped}\nRun the same command again to resume.")
        return 3
    print(f"Next: patchwork compare {exp.name}")
    return 0


def build_experiment_backend(exp):
    """The real model client and Docker provider for an experiment, with pre-flight checks."""
    from patchwork.llm import AnthropicClient, LLMError
    from patchwork.llm.anthropic import lookup_price
    from patchwork.sandbox import DockerSandboxProvider, docker_available

    try:
        llm = AnthropicClient.from_env()
    except ValueError as exc:
        raise SetupError(f"{exc}. Experiments call the Anthropic API.") from exc
    try:
        for model in sorted(exp.concrete_models()):
            lookup_price(model)
    except LLMError as exc:
        raise SetupError(str(exc)) from exc
    if not docker_available():
        raise SetupError("The Docker daemon is not reachable; the agent runs in Docker.")
    return llm, DockerSandboxProvider()


def cmd_compare(args: argparse.Namespace) -> int:
    from patchwork.experiments import ExperimentError, build_report
    from patchwork.failures import load_manual_tags

    target = Path(args.experiment)
    exp_dir = target if target.is_dir() else args.out / args.experiment
    failures = args.failures or args.out / f"{exp_dir.name}.failures.toml"
    try:
        manual = load_manual_tags(failures)
        report = build_report(exp_dir, manual=manual, cutoffs=args.cutoff)
    except (ExperimentError, ValueError) as exc:
        print(exc, file=sys.stderr)
        return 2
    print(report)
    (exp_dir / "report.md").write_text(report, encoding="utf-8")
    print(f"Wrote {exp_dir / 'report.md'}", file=sys.stderr)
    return 0


def cmd_show(args: argparse.Namespace) -> int:
    summary = args.run_dir / "summary.md"
    if summary.exists():
        print(summary.read_text())
        return 0
    results = args.run_dir / "results.json"
    if not results.exists():
        print(f"No results in {args.run_dir}", file=sys.stderr)
        return 2
    print(json.dumps(json.loads(results.read_text())["metrics"], indent=2))
    return 0


def cmd_view(args: argparse.Namespace) -> int:
    from patchwork.viewer import RunLoadError, build_viewer

    try:
        out = build_viewer(args.run_dir)
    except (RunLoadError, OSError) as exc:
        print(exc, file=sys.stderr)
        return 2
    print(f"Wrote {out}\nOpen it in a browser: {out.resolve().as_uri()}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="patchwork", description="An agent that fixes real bugs, or tells you why it couldn't."
    )
    parser.add_argument("--data", type=Path, default=DEFAULT_DATA, help="dataset directory")
    parser.add_argument("--cache", type=Path, default=DEFAULT_CACHE, help="git cache directory")
    sub = parser.add_subparsers(dest="command", required=True)

    mine = sub.add_parser("mine", help="mine closed, PR-fixed issues from GitHub")
    mine.add_argument("--repo", nargs="+", default=["all"], help="owner/name, or 'all'")
    mine.add_argument("--since", help="override the per-repo cutoff date (YYYY-MM-DD)")
    mine.set_defaults(func=cmd_mine)

    split = sub.add_parser("split", help="(re)assign dev/test splits and print counts")
    split.set_defaults(func=cmd_split)

    ev = sub.add_parser("eval", help="run a solver over the dataset")
    ev.add_argument(
        "--solver",
        default="baseline",
        choices=["baseline", "agent", "agent-fsm", "agent-loop", *CONTROL_SOLVERS],
        help="baseline: free BM25 ranking; agent: LLM reproduce stage only; agent-fsm: "
        "reproduce -> fix -> verify -> report state machine; agent-loop: one free-form "
        "tool-calling loop. The agent solvers run in Docker, cost money and need "
        "ANTHROPIC_API_KEY. oracle, noop and noop-empty are free evaluator-side "
        "controls (oracle submits the real fix; the others submit nothing useful) that check "
        "the evaluator itself; they are not agents.",
    )
    ev.add_argument(
        "--mode",
        default="reproduce-first",
        choices=["reproduce-first", "fix-directly"],
        help="agent-fsm/agent-loop: write a failing test first, or go straight to the fix",
    )
    ev.add_argument("--budget-steps", type=int, default=40, help="agent-*: model calls per issue")
    ev.add_argument("--budget-usd", type=float, default=2.0, help="agent-*: dollars per issue")
    ev.add_argument(
        "--budget-tokens", type=int, default=2_000_000, help="agent-*: tokens per issue"
    )
    ev.add_argument(
        "--budget-seconds", type=float, default=900.0, help="agent-*: wall-clock seconds per issue"
    )
    ev.add_argument(
        "--repro-attempts",
        type=int,
        default=3,
        help="agent-fsm: reproduction tries before giving up",
    )
    ev.add_argument("--model", default="claude-sonnet-4-5", help="agent solver: model id")
    ev.add_argument("--max-steps", type=int, default=20, help="agent solver: steps per stage")
    ev.add_argument(
        "--max-cost", type=float, default=0.5, help="agent solver: USD cap per issue's reproduce"
    )
    ev.add_argument("--split", default="dev", choices=["dev", "test", "all"])
    ev.add_argument(
        "--dry-run",
        action="store_true",
        help="print issues x arms x repeats and the worst-case dollars from the budget cap, "
        "then exit without running anything",
    )
    ev.add_argument(
        "--max-total-usd",
        type=float,
        help="agent solvers: stop cleanly, and record it, before total spend would pass this",
    )
    ev.add_argument(
        "--llm-cache",
        type=Path,
        metavar="DIR",
        help="agent solvers: replay identical model requests from DIR instead of re-billing them",
    )
    ev.add_argument(
        "--llm-cache-salt", default="", help="separates independent samples in the cache"
    )
    ev.add_argument("--limit", type=int, help="only run the first N selected issues")
    ev.add_argument("--issue", nargs="+", dest="ids", help="only these issue ids")
    ev.add_argument(
        "--created-after",
        type=date.fromisoformat,
        metavar="YYYY-MM-DD",
        help="only issues opened on or after this date (neutral filter, ADR 0016)",
    )
    ev.add_argument("--runs", type=Path, default=DEFAULT_RUNS, help="output directory")
    ev.add_argument("--milestone", action="store_true", help="allow the held-out test split")
    ev.set_defaults(func=cmd_eval)

    exp = sub.add_parser("experiment", help="run every arm of an experiments/*.toml config")
    exp.add_argument("config", type=Path, help="e.g. experiments/orchestration.toml")
    exp.add_argument("--split", choices=["dev", "test"], help="default: the config's split")
    exp.add_argument("--milestone", action="store_true", help="allow the held-out test split")
    exp.add_argument("--repeats", type=int, help="default: the config's repeats (2)")
    exp.add_argument("--limit", type=int, help="only the first N selected issues")
    exp.add_argument("--issue", nargs="+", dest="ids", help="only these issue ids")
    exp.add_argument("--created-after", type=date.fromisoformat, metavar="YYYY-MM-DD")
    exp.add_argument("--dry-run", action="store_true", help="print the plan and worst-case cost")
    exp.add_argument("--max-total-usd", type=float, help="stop cleanly before spend passes this")
    exp.add_argument("--out", type=Path, default=DEFAULT_EXPERIMENTS, help="experiments directory")
    exp.add_argument("--llm-cache", type=Path, help="model response cache (default: <cache>/llm)")
    exp.set_defaults(func=cmd_experiment)

    cmp_ = sub.add_parser("compare", help="markdown comparison of an experiment's arms")
    cmp_.add_argument("experiment", help="an experiment name, or a directory of arm-rep runs")
    cmp_.add_argument("--out", type=Path, default=DEFAULT_EXPERIMENTS)
    cmp_.add_argument(
        "--failures", type=Path, help="manual tags; default <out>/<name>.failures.toml"
    )
    cmp_.add_argument(
        "--cutoff",
        type=date.fromisoformat,
        action="append",
        metavar="YYYY-MM-DD",
        help="also split resolution rate by issue creation date at this day (repeatable)",
    )
    cmp_.set_defaults(func=cmd_compare)

    show = sub.add_parser("show", help="print a run's summary")
    show.add_argument("run_dir", type=Path)
    show.set_defaults(func=cmd_show)

    view = sub.add_parser("view", help="write a self-contained HTML trace viewer for a run")
    view.add_argument("run_dir", type=Path)
    view.set_defaults(func=cmd_view)

    from patchwork import cli_demo

    cli_demo.register(sub)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
