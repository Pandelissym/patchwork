"""Docker sandbox: one locked-down container per run, destroyed afterwards.

The container gets no network (``--network none``), no credentials (nothing from the host
environment is forwarded), all capabilities dropped, a non-root user and CPU, memory, pid and
wall-clock limits. The history-free snapshot is streamed in as a tar so the files belong to the
sandbox user; nothing on the host is bind-mounted.
"""

from __future__ import annotations

import io
import math
import subprocess
import tarfile
import time
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from types import TracebackType
from typing import Protocol, Self

from patchwork.sandbox.base import (
    MAX_CAPTURE_CHARS,
    WORKSPACE,
    ExecResult,
    SandboxError,
    normalize_path,
)

SANDBOX_UID = 1000
_TIMEOUT_EXIT_CODES = (124, 137)


@dataclass(frozen=True)
class Limits:
    cpus: float = 2.0
    memory: str = "2g"
    pids: int = 256
    tmp_size: str = "256m"
    lifetime_s: int = 3600  # the container stops itself even if we never get to destroy it


DEFAULT_LIMITS = Limits()


class DockerCli(Protocol):
    def __call__(
        self, args: Sequence[str], *, input: bytes | None = None, timeout: float | None = None
    ) -> subprocess.CompletedProcess[bytes]: ...


def run_docker(
    args: Sequence[str], *, input: bytes | None = None, timeout: float | None = None
) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(["docker", *args], input=input, capture_output=True, timeout=timeout)


def docker_available(cli: DockerCli = run_docker) -> bool:
    try:
        return cli(["info"], timeout=15).returncode == 0
    except OSError, subprocess.TimeoutExpired:
        return False


def _text(data: bytes) -> str:
    return data.decode("utf-8", errors="replace")[:MAX_CAPTURE_CHARS]


def snapshot_tar(snapshot: Path) -> bytes:
    """Tar of the snapshot's contents with ownership set to the sandbox user."""
    buf = io.BytesIO()

    def own(info: tarfile.TarInfo) -> tarfile.TarInfo:
        info.uid = info.gid = SANDBOX_UID
        info.uname = info.gname = ""
        return info

    with tarfile.open(fileobj=buf, mode="w") as tar:
        for child in sorted(snapshot.iterdir()):
            tar.add(child, arcname=child.name, filter=own)
    return buf.getvalue()


class DockerSandbox:
    def __init__(
        self,
        image: str,
        snapshot: Path,
        *,
        limits: Limits = DEFAULT_LIMITS,
        cli: DockerCli = run_docker,
    ) -> None:
        self._cli = cli
        self.limits = limits
        # ``-p no:warnings``: the image installs the newest pytest, and repos that set
        # ``filterwarnings = error`` then fail at collection on new pytest deprecations (ADR 0014).
        self.pytest_command = ["python", "-m", "pytest", "-p", "no:warnings"]
        self.name = f"patchwork-{uuid.uuid4().hex[:12]}"
        self._alive = False
        self._alive = True  # rm --force on a container that never started is harmless
        try:
            res = cli(self.run_args(image), timeout=120)
        except (OSError, subprocess.TimeoutExpired) as exc:
            self.destroy()
            raise SandboxError(f"docker run failed: {exc}") from exc
        if res.returncode != 0:
            self.destroy()
            raise SandboxError(f"docker run failed: {_text(res.stderr).strip()}")
        try:
            self._load(snapshot)
        except BaseException:
            self.destroy()
            raise

    def run_args(self, image: str) -> list[str]:
        lim = self.limits
        return [
            "run",
            "--detach",
            "--init",
            "--name",
            self.name,
            "--network",
            "none",
            "--user",
            f"{SANDBOX_UID}:{SANDBOX_UID}",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--cpus",
            str(lim.cpus),
            "--memory",
            lim.memory,
            "--memory-swap",
            lim.memory,
            "--pids-limit",
            str(lim.pids),
            "--tmpfs",
            f"/tmp:rw,size={lim.tmp_size},uid={SANDBOX_UID},gid={SANDBOX_UID}",
            "--label",
            "patchwork=sandbox",
            "--workdir",
            WORKSPACE,
            "--env",
            "HOME=/home/sandbox",
            "--env",
            "PYTHONDONTWRITEBYTECODE=1",
            image,
            "sleep",
            str(lim.lifetime_s),
        ]

    def _load(self, snapshot: Path) -> None:
        res = self._cli(
            ["exec", "-i", self.name, "tar", "-x", "-C", WORKSPACE, "-f", "-"],
            input=snapshot_tar(snapshot),
            timeout=300,
        )
        if res.returncode != 0:
            raise SandboxError(f"Could not copy the snapshot in: {_text(res.stderr).strip()}")

    def exec(self, cmd: Sequence[str], *, timeout: float = 120.0) -> ExecResult:
        args = ["exec", self.name, "timeout", "-s", "KILL", str(max(1, math.ceil(timeout))), *cmd]
        start = time.monotonic()
        try:
            res = self._cli(args, timeout=timeout + 15)
        except subprocess.TimeoutExpired:
            return ExecResult(137, stderr="Command timed out", timed_out=True)
        elapsed = time.monotonic() - start
        timed_out = res.returncode in _TIMEOUT_EXIT_CODES and elapsed >= math.ceil(timeout) - 1
        return ExecResult(res.returncode, _text(res.stdout), _text(res.stderr), timed_out)

    def read_file(self, path: str) -> str:
        rel = normalize_path(path)
        res = self._cli(["exec", self.name, "cat", "--", rel], timeout=60)
        if res.returncode != 0:
            raise SandboxError(f"Cannot read {rel}: {_text(res.stderr).strip()}")
        return _text(res.stdout)

    def write_file(self, path: str, content: str) -> None:
        rel = normalize_path(path)
        script = 'mkdir -p -- "$(dirname -- "$1")" && cat > "$1"'
        res = self._cli(
            ["exec", "-i", self.name, "sh", "-c", script, "sh", rel],
            input=content.encode("utf-8"),
            timeout=60,
        )
        if res.returncode != 0:
            raise SandboxError(f"Cannot write {rel}: {_text(res.stderr).strip()}")

    def list_dir(self, path: str = ".") -> list[str]:
        rel = normalize_path(path)
        res = self._cli(["exec", self.name, "ls", "-1Ap", "--", rel], timeout=60)
        if res.returncode != 0:
            raise SandboxError(f"Cannot list {rel}: {_text(res.stderr).strip()}")
        return _text(res.stdout).splitlines()

    def apply_patch(self, patch: str) -> None:
        """Apply via stdin, so no copy of the (ground-truth) patch stays in the container."""
        body = patch if patch.endswith("\n") else patch + "\n"
        res = self._cli(
            [
                "exec",
                "-i",
                self.name,
                "timeout",
                "-s",
                "KILL",
                "60",
                "git",
                "apply",
                "--whitespace=nowarn",
                "-",
            ],
            input=body.encode("utf-8"),
            timeout=90,
        )
        if res.returncode != 0:
            raise SandboxError(f"Patch did not apply: {_text(res.stderr + res.stdout).strip()}")

    def destroy(self) -> None:
        if self._alive:
            self._alive = False
            self._cli(["rm", "--force", "--volumes", self.name], timeout=60)

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.destroy()
