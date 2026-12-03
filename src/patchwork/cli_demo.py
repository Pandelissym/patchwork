"""Phase 6 commands: ``serve``, ``replay-issue`` and ``export-dataset``."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path


def cmd_serve(args: argparse.Namespace) -> int:
    from patchwork.app.config import AppConfig, ConfigError
    from patchwork.app.server import serve

    try:
        config = AppConfig.from_env(os.environ)
        serve(config)
    except (ConfigError, RuntimeError, ValueError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    return 0


def cmd_replay_issue(args: argparse.Namespace) -> int:
    from patchwork.app.config import ConfigError, allowlist_from_env
    from patchwork.app.github import GitHubError
    from patchwork.app.replay import HttpxReplayWriter, apply_replay, plan_replay
    from patchwork.dataset import load_issues

    issues = {i.id: i for i in load_issues(args.data / "issues")}
    if args.issue not in issues:
        print(f"error: no issue {args.issue!r} in {args.data / 'issues'}", file=sys.stderr)
        return 2
    try:
        plan = plan_replay(
            issues[args.issue],
            args.fork,
            allowed=allowlist_from_env(os.environ),
            trigger_label=os.environ.get("PATCHWORK_TRIGGER_LABEL", "patchwork"),
        )
    except (ConfigError, ValueError, GitHubError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(plan.describe())
    if not args.apply:
        print("\nDry run. Nothing was written. Pass --apply to create the branch and issue.")
        return 0
    token = os.environ.get("PATCHWORK_REPLAY_TOKEN", "")
    if not token:
        print("error: set PATCHWORK_REPLAY_TOKEN to a token that can write to the fork",
              file=sys.stderr)  # fmt: skip
        return 2
    try:
        url = apply_replay(plan, HttpxReplayWriter(token))
    except GitHubError as exc:
        print(f"error: {exc} (if the branch exists already, delete it on the fork first)",
              file=sys.stderr)  # fmt: skip
        return 2
    print("\nCreated:", url)
    return 0


def cmd_export_dataset(args: argparse.Namespace) -> int:
    from patchwork.dataset import load_issues
    from patchwork.dataset.export import export_dataset

    issues = load_issues(args.data / "issues")
    if not issues:
        print(f"error: no issues in {args.data / 'issues'}", file=sys.stderr)
        return 2
    manifest = export_dataset(issues, args.out)
    print(f"Wrote {manifest['issues']} issues to {args.out}")
    return 0


def register(sub: argparse._SubParsersAction) -> None:
    serve = sub.add_parser("serve", help="run the demo GitHub App webhook service (see ADR 0017)")
    serve.set_defaults(func=cmd_serve)

    replay = sub.add_parser(
        "replay-issue", help="re-open a dataset issue on the demo fork (dry run unless --apply)"
    )
    replay.add_argument("issue", help="dataset issue id, e.g. pallets__click-2956")
    replay.add_argument("--fork", required=True, help="your fork, owner/name; must be allowlisted")
    replay.add_argument("--apply", action="store_true", help="really write to GitHub")
    replay.set_defaults(func=cmd_replay_issue)

    export = sub.add_parser("export-dataset", help="write a publishable copy of the dataset")
    export.add_argument("--out", type=Path, default=Path("dist/dataset"))
    export.set_defaults(func=cmd_export_dataset)
