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
    )
    print()
    print((run_dir / "summary.md").read_text().split("\n\n| Issue")[0])
    print(f"\nWrote {run_dir / 'results.json'}")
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

    show = sub.add_parser("show", help="print a run's summary")
    show.add_argument("run_dir", type=Path)
    show.set_defaults(func=cmd_show)

    view = sub.add_parser("view", help="write a self-contained HTML trace viewer for a run")
    view.add_argument("run_dir", type=Path)
    view.set_defaults(func=cmd_view)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
