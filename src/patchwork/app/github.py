"""GitHub access for the demo app, behind a small protocol (ADR 0018).

The protocol has no merge, close, delete or force-push operation, so the app cannot do those
things whatever the code above it decides. ``HttpxGitHub`` is the real client; ``FakeGitHub``
records calls for tests.
"""

from __future__ import annotations

import base64
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

import httpx

API = "https://api.github.com"
_REPO = re.compile(r"^[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}$")
_BRANCH = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,99}$")
_SHA = re.compile(r"^[0-9a-f]{40}$")


class GitHubError(RuntimeError):
    """A GitHub call failed. Messages never contain tokens or request headers."""


@dataclass(frozen=True)
class PullRequest:
    number: int
    url: str


class GitHubClient(Protocol):
    """Everything the app may do on GitHub: read a ref, push one new branch, open a draft PR,
    comment."""

    def default_branch(self, repo: str) -> str: ...

    def branch_sha(self, repo: str, branch: str) -> str: ...

    def commit_files(
        self,
        repo: str,
        *,
        base_sha: str,
        files: Mapping[str, str | None],
        message: str,
        branch: str,
    ) -> str:
        """Create ``branch`` (which must not exist) holding one commit on ``base_sha``.

        ``files`` maps path to new content, or ``None`` to delete. Returns the commit sha.
        """
        ...

    def open_draft_pr(
        self, repo: str, *, title: str, body: str, head: str, base: str
    ) -> PullRequest: ...

    def comment(self, repo: str, issue_number: int, body: str) -> str:
        """Post an issue comment and return its URL."""
        ...


def check_repo(repo: str) -> str:
    if not _REPO.match(repo) or any(p in (".", "..") for p in repo.split("/")):
        raise GitHubError(f"invalid repository name: {repo!r}")
    return repo


def check_branch(branch: str) -> str:
    if (
        not _BRANCH.match(branch)
        or any(p in ("", ".", "..") for p in branch.split("/"))
        or ".." in branch
        or branch.endswith((".lock", "."))
    ):
        raise GitHubError(f"invalid branch name: {branch!r}")
    return branch


def check_sha(sha: str) -> str:
    if not _SHA.match(sha):
        raise GitHubError("expected a 40-character commit sha")
    return sha


# --- fake -------------------------------------------------------------------------------------


@dataclass
class FakeGitHub:
    """In-memory GitHub for tests. ``calls`` holds ``(method, kwargs)`` in order."""

    branches: dict[str, str] = field(default_factory=lambda: {"main": "a" * 40})
    calls: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    fail_on: set[str] = field(default_factory=set)

    def _record(self, name: str, **kwargs: Any) -> None:
        self.calls.append((name, kwargs))
        if name in self.fail_on:
            raise GitHubError(f"{name} failed (fake)")

    def named(self, name: str) -> list[dict[str, Any]]:
        return [kw for n, kw in self.calls if n == name]

    def default_branch(self, repo: str) -> str:
        self._record("default_branch", repo=repo)
        return "main"

    def branch_sha(self, repo: str, branch: str) -> str:
        self._record("branch_sha", repo=repo, branch=branch)
        if branch not in self.branches:
            raise GitHubError(f"no such branch: {branch}")
        return self.branches[branch]

    def commit_files(
        self,
        repo: str,
        *,
        base_sha: str,
        files: Mapping[str, str | None],
        message: str,
        branch: str,
    ) -> str:
        check_branch(branch)
        self._record(
            "commit_files",
            repo=repo,
            base_sha=base_sha,
            files=dict(files),
            message=message,
            branch=branch,
        )
        if branch in self.branches:
            raise GitHubError("branch already exists")
        self.branches[branch] = "b" * 40
        return self.branches[branch]

    def open_draft_pr(
        self, repo: str, *, title: str, body: str, head: str, base: str
    ) -> PullRequest:
        self._record("open_draft_pr", repo=repo, title=title, body=body, head=head, base=base)
        return PullRequest(number=1, url=f"https://github.com/{repo}/pull/1")

    def comment(self, repo: str, issue_number: int, body: str) -> str:
        self._record("comment", repo=repo, issue_number=issue_number, body=body)
        return f"https://github.com/{repo}/issues/{issue_number}#issuecomment-1"


# --- real client ------------------------------------------------------------------------------


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def openssl_rs256(key_path: Path, message: bytes) -> bytes:
    """Sign ``message`` with the PEM key at ``key_path`` using the ``openssl`` binary.

    This keeps the app free of a crypto dependency (ADR 0018). The key is passed as a path and
    never appears on a command line or in logs.
    """
    out = subprocess.run(
        ["openssl", "dgst", "-sha256", "-sign", str(key_path)],
        input=message,
        capture_output=True,
        timeout=10,
    )
    if out.returncode != 0:
        raise GitHubError("openssl could not sign the app JWT (is the key a valid RSA PEM?)")
    return out.stdout


def app_jwt(
    app_id: str,
    key_path: Path,
    *,
    now: float | None = None,
    signer: Callable[[Path, bytes], bytes] = openssl_rs256,
) -> str:
    """A GitHub App JWT: RS256, issued 60 s in the past, valid 9 minutes (the limit is 10)."""
    t = int(now if now is not None else time.time())
    head = _b64url(json.dumps({"alg": "RS256", "typ": "JWT"}).encode())
    claims = _b64url(json.dumps({"iat": t - 60, "exp": t + 540, "iss": app_id}).encode())
    signing_input = f"{head}.{claims}".encode()
    return f"{head}.{claims}.{_b64url(signer(key_path, signing_input))}"


class InstallationToken:
    """Mints and caches a short-lived installation token scoped to one repository."""

    def __init__(
        self,
        http: httpx.Client,
        *,
        app_id: str,
        key_path: Path,
        installation_id: int,
        repo: str,
        signer: Callable[[Path, bytes], bytes] = openssl_rs256,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._http, self._app_id, self._key_path = http, app_id, key_path
        self._installation, self._repo = installation_id, check_repo(repo)
        self._signer, self._clock = signer, clock
        self._token = ""
        self._expires = 0.0

    def __call__(self) -> str:
        if self._token and self._clock() < self._expires - 60:
            return self._token
        jwt = app_jwt(self._app_id, self._key_path, now=self._clock(), signer=self._signer)
        resp = self._http.post(
            f"/app/installations/{int(self._installation)}/access_tokens",
            headers={"Authorization": f"Bearer {jwt}"},
            json={
                "repositories": [self._repo.split("/", 1)[1]],  # least privilege: this repo only
                "permissions": {"contents": "write", "pull_requests": "write", "issues": "write"},
            },
        )
        data = _json(resp, "installation token")
        self._token = str(data["token"])
        # GitHub tokens last an hour; refresh a little early rather than parse the expiry.
        self._expires = self._clock() + 3300
        return self._token


def _json(resp: httpx.Response, what: str) -> dict[str, Any]:
    if resp.status_code >= 300:
        raise GitHubError(f"{what}: HTTP {resp.status_code}")
    try:
        data = resp.json()
    except ValueError as exc:
        raise GitHubError(f"{what}: response was not JSON") from exc
    if not isinstance(data, dict):
        raise GitHubError(f"{what}: unexpected response")
    return data


class HttpxGitHub:
    """``GitHubClient`` over the REST API. ``token`` is called per request (so it can refresh)."""

    def __init__(self, token: Callable[[], str], http: httpx.Client | None = None) -> None:
        self._token = token
        self._http = http or httpx.Client(base_url=API, timeout=30.0)

    def _req(self, method: str, path: str, what: str, **kw: Any) -> dict[str, Any]:
        headers = {
            "Authorization": f"Bearer {self._token()}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "patchwork-demo",
        }
        try:
            resp = self._http.request(method, path, headers=headers, **kw)
        except httpx.HTTPError as exc:
            raise GitHubError(f"{what}: {type(exc).__name__}") from exc
        return _json(resp, what)

    def default_branch(self, repo: str) -> str:
        data = self._req("GET", f"/repos/{check_repo(repo)}", "get repository")
        return check_branch(str(data["default_branch"]))

    def branch_sha(self, repo: str, branch: str) -> str:
        path = f"/repos/{check_repo(repo)}/git/ref/heads/{check_branch(branch)}"
        return check_sha(str(self._req("GET", path, "get branch")["object"]["sha"]))

    def commit_files(
        self,
        repo: str,
        *,
        base_sha: str,
        files: Mapping[str, str | None],
        message: str,
        branch: str,
    ) -> str:
        base = f"/repos/{check_repo(repo)}/git"
        check_sha(base_sha)
        check_branch(branch)
        tree_sha = self._req("GET", f"{base}/commits/{base_sha}", "get base commit")["tree"]["sha"]
        entries: list[dict[str, Any]] = []
        for path, content in files.items():
            if content is None:
                entries.append({"path": path, "mode": "100644", "type": "blob", "sha": None})
                continue
            blob = self._req(
                "POST",
                f"{base}/blobs",
                "create blob",
                json={"content": content, "encoding": "utf-8"},
            )
            entries.append({"path": path, "mode": "100644", "type": "blob", "sha": blob["sha"]})
        tree = self._req(
            "POST", f"{base}/trees", "create tree", json={"base_tree": tree_sha, "tree": entries}
        )
        commit = self._req(
            "POST",
            f"{base}/commits",
            "create commit",
            json={"message": message, "tree": tree["sha"], "parents": [base_sha]},
        )
        self._req(
            "POST",
            f"{base}/refs",
            "create branch",
            json={"ref": f"refs/heads/{branch}", "sha": commit["sha"]},
        )
        return str(commit["sha"])

    def open_draft_pr(
        self, repo: str, *, title: str, body: str, head: str, base: str
    ) -> PullRequest:
        data = self._req(
            "POST",
            f"/repos/{check_repo(repo)}/pulls",
            "open pull request",
            json={
                "title": title,
                "body": body,
                "head": check_branch(head),
                "base": check_branch(base),
                "draft": True,
                "maintainer_can_modify": False,
            },
        )
        return PullRequest(number=int(data["number"]), url=str(data["html_url"]))

    def comment(self, repo: str, issue_number: int, body: str) -> str:
        data = self._req(
            "POST",
            f"/repos/{check_repo(repo)}/issues/{int(issue_number)}/comments",
            "post comment",
            json={"body": body},
        )
        return str(data["html_url"])


def installation_client(
    *, app_id: str, key_path: Path, installation_id: int, repo: str
) -> HttpxGitHub:
    """The real client for one webhook delivery: an installation token scoped to ``repo``."""
    http = httpx.Client(base_url=API, timeout=30.0)
    token = InstallationToken(
        http, app_id=app_id, key_path=key_path, installation_id=installation_id, repo=repo
    )
    return HttpxGitHub(token, http)


# --- turning a diff into file contents --------------------------------------------------------

MAX_FILES = 50
MAX_FILE_BYTES = 500_000


class PatchRejected(ValueError):
    """The patch is not something the app will push (unsafe path, binary, too large, ...)."""


def safe_path(path: str) -> str:
    parts = path.split("/")
    if (
        not path
        or path.startswith("/")
        or "\\" in path
        or any(p in ("", ".", "..") for p in parts)
        or parts[0] in (".git", ".github")
        or len(path) > 300
    ):
        raise PatchRejected(f"refusing to touch path {path[:80]!r}")
    return path


def _walk(root: Path) -> dict[str, tuple[str, bytes]]:
    """Every file or symlink under ``root`` as ``{relpath: (kind, content-or-target)}``."""
    found: dict[str, tuple[str, bytes]] = {}
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        base = Path(dirpath)
        for name in [*dirnames, *filenames]:
            p = base / name
            rel = p.relative_to(root).as_posix()
            if p.is_symlink():
                found[rel] = ("link", os.readlink(p).encode())
            elif p.is_file():
                data = p.read_bytes()
                found[rel] = ("exec" if os.access(p, os.X_OK) else "file", data)
    return found


def _no_symlink_in_chain(root: Path, rel: str) -> None:
    cur = root
    for part in rel.split("/"):
        cur = cur / part
        if cur.is_symlink():
            raise PatchRejected(f"{rel} passes through a symlink")


def patch_to_files(
    snapshot: Path, diff: str, extra: Mapping[str, str] | None = None
) -> dict[str, str | None]:
    """Apply ``diff`` to a scratch copy of ``snapshot`` and return what changed.

    The changed set comes from comparing the trees afterwards, not from parsing diff headers, so
    quoting, renames and odd names cannot hide a file from the checks. Paths under ``.git`` or
    ``.github`` (workflows would run with the repository's secrets), absolute or parent-relative
    paths, symlinks (also as a parent directory), executable files (their mode would be lost),
    binary and oversize files are refused.
    """
    for p in extra or {}:
        safe_path(p)
    if "GIT binary patch" in diff or "Binary files" in diff:
        raise PatchRejected("binary changes are not supported")
    with tempfile.TemporaryDirectory(prefix="patchwork-apply-") as tmp:
        work = Path(tmp) / "tree"
        shutil.copytree(snapshot, work, symlinks=True)
        before = _walk(work)
        if diff.strip():
            applied = subprocess.run(
                ["git", "apply", "--whitespace=nowarn", "-"],
                cwd=work,
                input=diff.encode(),
                capture_output=True,
            )
            if applied.returncode != 0:
                raise PatchRejected("the patch does not apply to the snapshot")
        for rel, content in (extra or {}).items():
            _no_symlink_in_chain(work, rel)
            target = work / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
        after = _walk(work)
        changed = sorted(p for p in before.keys() | after.keys() if before.get(p) != after.get(p))
        if not changed:
            raise PatchRejected("the patch changes no files")
        if len(changed) > MAX_FILES:
            raise PatchRejected(f"the patch touches {len(changed)} files (limit {MAX_FILES})")
        files: dict[str, str | None] = {}
        for rel in changed:
            safe_path(rel)
            kinds = {before.get(rel, ("", b""))[0], after.get(rel, ("", b""))[0]}
            if "link" in kinds:
                raise PatchRejected(f"{rel} is a symlink")
            if "exec" in kinds:
                raise PatchRejected(f"{rel} is executable; its mode would not be preserved")
            if rel not in after:
                files[rel] = None
                continue
            data = after[rel][1]
            if len(data) > MAX_FILE_BYTES:
                raise PatchRejected(f"{rel} is larger than {MAX_FILE_BYTES} bytes")
            try:
                files[rel] = data.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise PatchRejected(f"{rel} is not UTF-8 text") from exc
        return files
