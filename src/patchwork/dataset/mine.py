"""Mine closed bug issues fixed by a single merged PR, following the proposal's selection rules."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import PurePosixPath
from typing import Any

from patchwork.dataset.github import GitHubClient
from patchwork.dataset.schema import Category, Issue
from patchwork.dataset.split import assign_split
from patchwork.repo.checkout import RepoCache, git

ISSUES_QUERY = """
query($owner: String!, $name: String!, $after: String) {
  repository(owner: $owner, name: $name) {
    issues(states: CLOSED, first: 50, after: $after,
           orderBy: {field: CREATED_AT, direction: DESC}) {
      pageInfo { hasNextPage endCursor }
      nodes {
        number title body createdAt stateReason
        issueType { name }
        labels(first: 30) { nodes { name } }
        closedByPullRequestsReferences(first: 10, includeClosedPrs: true) {
          nodes {
            number merged
            repository { nameWithOwner }
            mergeCommit { oid }
            files(first: 100) { nodes { path } }
          }
        }
      }
    }
  }
}
"""

NETWORK_PATTERN = re.compile(
    r"\b(requests\.(get|post|put|request)|urlopen|httpx\.(get|post|Client)|"
    r"socket\.create_connection|aiohttp\.ClientSession)\b"
)
NON_SOURCE_DIRS = {"docs", "doc", "examples", "benchmarks", "scripts", ".github"}


def is_test_path(path: str) -> bool:
    p = PurePosixPath(path)
    if {"tests", "test", "testing"}.intersection(p.parts[:-1]):
        return True
    return p.name.startswith("test_") or p.name.endswith("_test.py") or p.name == "conftest.py"


def is_source_path(path: str) -> bool:
    p = PurePosixPath(path)
    return (
        p.suffix == ".py"
        and not is_test_path(path)
        and not NON_SOURCE_DIRS.intersection(p.parts[:-1])
        and p.name not in {"setup.py", "noxfile.py", "conftest.py"}
    )


def split_diff(diff: str) -> dict[str, str]:
    """Split a unified ``git diff`` into per-file chunks keyed by the new path."""
    chunks: dict[str, str] = {}
    for chunk in re.split(r"(?m)^(?=diff --git )", diff):
        if not chunk.startswith("diff --git "):
            continue
        header = chunk.splitlines()[0]
        match = re.match(r"diff --git a/(.+?) b/(.+)$", header)
        if match:
            chunks[match.group(2)] = chunk
    return chunks


def derive_category(labels: list[str], issue_type: str | None) -> Category | None:
    names = [n.lower() for n in labels] + ([issue_type.lower()] if issue_type else [])
    rules: list[tuple[Category, tuple[str, ...]]] = [
        ("duplicate", ("duplicate",)),
        ("question", ("question", "support")),
        ("feature", ("feature", "enhancement")),
        ("bug", ("bug", "regression", "defect")),
    ]
    for category, needles in rules:
        if any(needle in name for name in names for needle in needles):
            return category
    return None


@dataclass
class MineReport:
    repo: str
    kept: list[Issue] = field(default_factory=list)
    rejected: Counter[str] = field(default_factory=Counter)


def select_pr(node: dict[str, Any], repo: str) -> tuple[dict[str, Any] | None, str | None]:
    """Return the single merged in-repo PR that closed the issue, or a rejection reason."""
    if node.get("stateReason") != "COMPLETED":
        return None, "not_completed"
    prs = [
        pr
        for pr in node["closedByPullRequestsReferences"]["nodes"]
        if pr["merged"] and pr["repository"]["nameWithOwner"].lower() == repo.lower()
    ]
    if not prs:
        return None, "no_merged_pr"
    if len(prs) > 1:
        return None, "multiple_prs"
    if not prs[0].get("mergeCommit"):
        return None, "no_merge_commit"
    return prs[0], None


def build_issue(
    node: dict[str, Any], pr: dict[str, Any], repo: str, base_commit: str, diff: str
) -> tuple[Issue | None, str | None]:
    """Apply the file-level selection rules to a candidate and build the record."""
    chunks = split_diff(diff)
    pr_files = {f["path"] for f in pr["files"]["nodes"]}
    if pr_files and set(chunks) != pr_files:
        return None, "diff_mismatch"  # e.g. rebase-merged multi-commit PR
    tests = sorted(p for p in chunks if is_test_path(p))
    src = sorted(p for p in chunks if is_source_path(p))
    if not src:
        return None, "no_source_change"
    if not tests:
        return None, "no_test_change"
    test_patch = "".join(chunks[p] for p in tests)
    if NETWORK_PATTERN.search(test_patch):
        return None, "needs_network"

    labels = [lbl["name"] for lbl in node["labels"]["nodes"]]
    issue_type = (node.get("issueType") or {}).get("name")
    issue_id = Issue.make_id(repo, node["number"])
    return (
        Issue(
            id=issue_id,
            repo=repo,
            number=node["number"],
            title=node["title"],
            body=node.get("body") or "",
            labels=labels,
            category=derive_category(labels, issue_type),
            created_at=node["createdAt"],
            base_commit=base_commit,
            fix_pr=pr["number"],
            fix_commit=pr["mergeCommit"]["oid"],
            src_files_changed=src,
            test_files_changed=tests,
            fix_patch="".join(c for p, c in chunks.items() if p not in tests),
            test_patch=test_patch,
            split=assign_split(issue_id),
        ),
        None,
    )


def iter_closed_issues(
    client: GitHubClient, repo: str, since: datetime
) -> Iterator[dict[str, Any]]:
    owner, name = repo.split("/")
    after = None
    while True:
        data = client.graphql(ISSUES_QUERY, {"owner": owner, "name": name, "after": after})
        page = data["repository"]["issues"]
        for node in page["nodes"]:
            if datetime.fromisoformat(node["createdAt"]) < since:
                return
            yield node
        if not page["pageInfo"]["hasNextPage"]:
            return
        after = page["pageInfo"]["endCursor"]


def mine_repo(client: GitHubClient, cache: RepoCache, repo: str, since: datetime) -> MineReport:
    report = MineReport(repo=repo)
    bare = cache.ensure_clone(repo, fetch=True)
    for node in iter_closed_issues(client, repo, since):
        pr, reason = select_pr(node, repo)
        if pr is None:
            report.rejected[reason or "unknown"] += 1
            continue
        fix_commit = pr["mergeCommit"]["oid"]
        try:
            cache.ensure_commit(repo, fix_commit)
            base_commit = git("rev-parse", f"{fix_commit}^1", cwd=bare).strip()
            diff = git("diff", "--no-color", "--no-ext-diff", base_commit, fix_commit, cwd=bare)
        except RuntimeError:
            report.rejected["git_error"] += 1
            continue
        issue, reason = build_issue(node, pr, repo, base_commit, diff)
        if issue is None:
            report.rejected[reason or "unknown"] += 1
        else:
            report.kept.append(issue)
    return report
