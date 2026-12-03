"""Re-open a historical dataset issue on the demo fork (ADR 0017).

Planning is pure and offline. Applying needs a personal token with write access to the fork and
is only ever done by an explicit ``--apply``; the default is a dry run that prints the plan.

What gets copied is the issue title and body (sanitised so no one is pinged) and a pointer back
to the upstream issue. The fix, the test patch and the fix commit are never copied: the branch
is cut at ``base_commit``, so the fork holds the code as it was before the fix.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol

import httpx

from patchwork.app.config import PROTECTED_REPOS, REPO_RE
from patchwork.app.github import API, GitHubError, check_branch, check_repo, check_sha
from patchwork.app.security import sanitize_line, sanitize_text
from patchwork.dataset.schema import Issue


@dataclass(frozen=True)
class ReplayPlan:
    fork: str
    branch: str  # created on the fork at ``base_sha``
    base_sha: str
    title: str
    body: str
    labels: tuple[str, ...]

    def describe(self) -> str:
        return (
            f"fork:    {self.fork}\n"
            f"branch:  {self.branch} at {self.base_sha}\n"
            f"title:   {self.title}\n"
            f"labels:  {', '.join(self.labels)}\n"
            f"--- body ---\n{self.body}"
        )


class ReplayWriter(Protocol):
    def create_branch(self, repo: str, branch: str, sha: str) -> None: ...

    def create_issue(self, repo: str, title: str, body: str, labels: list[str]) -> str: ...


def plan_replay(
    issue: Issue, fork: str, *, allowed: frozenset[str], trigger_label: str = "patchwork"
) -> ReplayPlan:
    fork = fork.lower()
    if not REPO_RE.match(fork):
        raise ValueError(f"not an owner/name repository: {fork!r}")
    if fork in PROTECTED_REPOS or fork == issue.repo.lower():
        raise ValueError(f"{fork} is the upstream project; replay only targets your fork")
    if fork not in allowed:
        raise ValueError(f"{fork} is not in PATCHWORK_ALLOWED_REPOS")
    branch = f"demo/{issue.repo.split('/')[1]}-{issue.number}"
    body = (
        sanitize_text(issue.body, 8000)
        + f"\n\n---\n_Replayed from the dataset for a demo. Base code: branch `{branch}`._"
    )
    return ReplayPlan(
        fork=fork,
        branch=check_branch(branch),
        base_sha=check_sha(issue.base_commit),
        title=sanitize_line(issue.title, 200),
        body=body,
        labels=(trigger_label, f"base:{branch}"),
    )


def apply_replay(plan: ReplayPlan, writer: ReplayWriter) -> str:
    """Create the branch, then the labelled issue (the label is what triggers the app)."""
    writer.create_branch(plan.fork, plan.branch, plan.base_sha)
    return writer.create_issue(plan.fork, plan.title, plan.body, list(plan.labels))


class HttpxReplayWriter:
    def __init__(self, token: str, http: httpx.Client | None = None) -> None:
        self._http = http or httpx.Client(base_url=API, timeout=30.0)
        self._headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "patchwork-demo",
        }

    def _post(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        what = f"POST {path.split('/')[-1]}"
        try:
            resp = self._http.post(path, headers=self._headers, json=payload)
            data = resp.json() if resp.status_code < 300 else {}
        except (httpx.HTTPError, ValueError) as exc:
            raise GitHubError(f"{what}: {type(exc).__name__}") from exc
        if resp.status_code >= 300:
            raise GitHubError(f"{what}: HTTP {resp.status_code}")
        return data

    def create_branch(self, repo: str, branch: str, sha: str) -> None:
        self._post(
            f"/repos/{check_repo(repo)}/git/refs",
            {"ref": f"refs/heads/{check_branch(branch)}", "sha": check_sha(sha)},
        )

    def create_issue(self, repo: str, title: str, body: str, labels: list[str]) -> str:
        data = self._post(
            f"/repos/{check_repo(repo)}/issues", {"title": title, "body": body, "labels": labels}
        )
        return str(data["html_url"])
