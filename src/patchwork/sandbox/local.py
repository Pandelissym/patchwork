"""A temp-directory sandbox for offline unit tests.

NOT SECURE. ``LocalSandbox`` runs commands as the current user on the host with the host's
network and filesystem access. It only isolates the working copy and the environment variables.
Never point it at untrusted code outside of a test; the eval CLI deliberately cannot select it.
"""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import sys
import tempfile
from collections.abc import Mapping, Sequence
from pathlib import Path
from types import TracebackType
from typing import Self

from patchwork.sandbox.base import (
    MAX_CAPTURE_CHARS,
    ExecResult,
    PathEscapeError,
    SandboxError,
    normalize_path,
)


class LocalSandbox:
    def __init__(self, snapshot: Path, *, extra_env: Mapping[str, str] | None = None) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="patchwork-local-")).resolve()
        shutil.copytree(snapshot, self.root, symlinks=True, dirs_exist_ok=True)
        self.pytest_command = [sys.executable, "-m", "pytest"]
        self._env = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "HOME": str(self.root),
            "LANG": "C.UTF-8",
            "PYTHONDONTWRITEBYTECODE": "1",
            **(extra_env or {}),
        }

    def _resolve(self, path: str) -> Path:
        target = (self.root / normalize_path(path)).resolve()
        if not target.is_relative_to(self.root):
            raise PathEscapeError(f"Path {path!r} resolves outside the workspace")
        return target

    def exec(self, cmd: Sequence[str], *, timeout: float = 120.0) -> ExecResult:
        try:
            proc = subprocess.Popen(
                list(cmd),
                cwd=self.root,
                env=self._env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                errors="replace",
                start_new_session=True,
            )
        except FileNotFoundError:
            return ExecResult(127, stderr=f"{cmd[0]}: command not found")
        try:
            out, err = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)
            out, err = proc.communicate()
            return ExecResult(
                137, (out or "")[:MAX_CAPTURE_CHARS], (err or "")[:MAX_CAPTURE_CHARS], True
            )
        return ExecResult(proc.returncode, out[:MAX_CAPTURE_CHARS], err[:MAX_CAPTURE_CHARS])

    def read_file(self, path: str) -> str:
        return self._resolve(path).read_text(encoding="utf-8", errors="replace")

    def write_file(self, path: str, content: str) -> None:
        target = self._resolve(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")

    def list_dir(self, path: str = ".") -> list[str]:
        target = self._resolve(path)
        if not target.is_dir():
            raise SandboxError(f"Not a directory: {path}")
        return sorted(p.name + ("/" if p.is_dir() else "") for p in target.iterdir())

    def apply_patch(self, patch: str) -> None:
        patch_file = self.root.parent / f"{self.root.name}.patch"
        patch_file.write_text(patch if patch.endswith("\n") else patch + "\n", encoding="utf-8")
        try:
            res = self.exec(["git", "apply", "--whitespace=nowarn", str(patch_file)], timeout=60)
        finally:
            patch_file.unlink(missing_ok=True)
        if not res.ok:
            raise SandboxError(f"Patch did not apply: {res.output.strip()}")

    def destroy(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.destroy()


class LocalSandboxProvider:
    """Test-only provider; see the module warning."""

    def __init__(self, extra_env: Mapping[str, str] | None = None) -> None:
        self._extra_env = extra_env

    def open(self, repo: str, commit: str, snapshot: Path) -> LocalSandbox:
        return LocalSandbox(snapshot, extra_env=self._extra_env)
