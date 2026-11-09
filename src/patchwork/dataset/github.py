"""Minimal read-only GitHub GraphQL client."""

from __future__ import annotations

import os
import shutil
import subprocess
import time
from typing import Any

import httpx

GRAPHQL_URL = "https://api.github.com/graphql"


class GitHubError(RuntimeError):
    pass


def resolve_token() -> str:
    if token := os.environ.get("GITHUB_TOKEN"):
        return token
    if shutil.which("gh"):
        out = subprocess.run(["gh", "auth", "token"], capture_output=True, text=True)
        if out.returncode == 0 and out.stdout.strip():
            return out.stdout.strip()
    raise GitHubError("No GitHub token: set GITHUB_TOKEN or log in with `gh auth login`.")


class GitHubClient:
    def __init__(self, token: str | None = None, *, max_retries: int = 5) -> None:
        self._http = httpx.Client(
            headers={"Authorization": f"Bearer {token or resolve_token()}"},
            timeout=60,
        )
        self._max_retries = max_retries

    def graphql(self, query: str, variables: dict[str, Any]) -> dict[str, Any]:
        for attempt in range(self._max_retries):
            resp = self._http.post(GRAPHQL_URL, json={"query": query, "variables": variables})
            if resp.status_code in (403, 429, 502, 503, 504):
                retry_after = float(resp.headers.get("retry-after", 2**attempt))
                time.sleep(min(retry_after, 60))
                continue
            resp.raise_for_status()
            payload = resp.json()
            if payload.get("errors"):
                raise GitHubError(str(payload["errors"]))
            return payload["data"]
        raise GitHubError(f"GitHub API kept failing after {self._max_retries} attempts")

    def close(self) -> None:
        self._http.close()
