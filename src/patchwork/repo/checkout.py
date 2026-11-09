"""Cached bare clones plus history-free snapshots of individual commits."""

from __future__ import annotations

import io
import shutil
import subprocess
import tarfile
from pathlib import Path

SKIP_DIRS = {".git", ".tox", ".nox", ".venv", "venv", "build", "dist", "node_modules"}


def git(*args: str, cwd: Path | None = None) -> str:
    out = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)
    if out.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {out.stderr.strip()}")
    return out.stdout


class RepoCache:
    """Keeps ``<root>/repos/<owner>__<name>.git`` and ``<root>/snapshots/<owner>__<name>/<sha>``."""

    def __init__(self, root: Path, remote_template: str = "https://github.com/{repo}.git") -> None:
        self.root = root
        self.remote_template = remote_template

    def bare_path(self, repo: str) -> Path:
        return self.root / "repos" / f"{repo.replace('/', '__')}.git"

    def ensure_clone(self, repo: str, *, fetch: bool = False) -> Path:
        bare = self.bare_path(repo)
        if not bare.exists():
            bare.parent.mkdir(parents=True, exist_ok=True)
            git("clone", "--bare", "--quiet", self.remote_template.format(repo=repo), str(bare))
        elif fetch:
            git("fetch", "--quiet", "origin", "+refs/heads/*:refs/heads/*", cwd=bare)
        return bare

    def ensure_commit(self, repo: str, sha: str) -> Path:
        """Return the bare clone, fetching ``sha`` if it is not present yet."""
        bare = self.ensure_clone(repo)
        if subprocess.run(["git", "cat-file", "-e", f"{sha}^{{commit}}"], cwd=bare).returncode:
            git("fetch", "--quiet", "origin", sha, cwd=bare)
        return bare

    def export(self, repo: str, sha: str) -> Path:
        """Return a plain snapshot of ``repo`` at ``sha``, with no ``.git`` history.

        A worktree would expose later commits (including the real fix) through its ``.git``
        link, so agents only ever get an exported tree.
        """
        path = self.root / "snapshots" / repo.replace("/", "__") / sha
        if not path.exists():
            bare = self.ensure_commit(repo, sha)
            tmp = path.with_name(sha + ".partial")
            shutil.rmtree(tmp, ignore_errors=True)
            tmp.mkdir(parents=True)
            archive = subprocess.run(
                ["git", "archive", "--format=tar", sha], cwd=bare, capture_output=True, check=True
            )
            with tarfile.open(fileobj=io.BytesIO(archive.stdout)) as tar:
                tar.extractall(tmp, filter="data")
            tmp.rename(path)
        return path


def list_source_files(root: Path, suffix: str = ".py") -> list[str]:
    """Repo-relative POSIX paths of source files, skipping VCS and build dirs."""
    files = []
    for path in root.rglob(f"*{suffix}"):
        rel = path.relative_to(root)
        if not SKIP_DIRS.intersection(rel.parts) and path.is_file():
            files.append(rel.as_posix())
    return sorted(files)
