"""The sandbox contract and the helpers every implementation shares."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from types import TracebackType
from typing import Protocol, Self

WORKSPACE = "/workspace"
MAX_CAPTURE_CHARS = 1_000_000  # per stream; tools truncate much harder before the model sees it


class SandboxError(RuntimeError):
    """The sandbox itself failed (not the command running inside it)."""


class PathEscapeError(SandboxError, ValueError):
    """A path tried to leave the workspace."""


@dataclass(frozen=True)
class ExecResult:
    exit_code: int
    stdout: str = ""
    stderr: str = ""
    timed_out: bool = False

    @property
    def output(self) -> str:
        return self.stdout + (("\n" if self.stdout else "") + self.stderr if self.stderr else "")

    @property
    def ok(self) -> bool:
        return self.exit_code == 0 and not self.timed_out


def normalize_path(path: str) -> str:
    """Workspace-relative POSIX path for ``path``, or ``PathEscapeError`` if it escapes.

    Accepts relative paths and absolute ones under ``/workspace``. ``..`` is resolved
    lexically and may not climb above the root.
    """
    raw = path.strip()
    if not raw or "\x00" in raw:
        raise PathEscapeError(f"Invalid path: {path!r}")
    pure = PurePosixPath(raw)
    if pure.is_absolute():
        try:
            pure = pure.relative_to(WORKSPACE)
        except ValueError:
            raise PathEscapeError(f"Path {path!r} is outside {WORKSPACE}") from None
    parts: list[str] = []
    for part in pure.parts:
        if part == "..":
            if not parts:
                raise PathEscapeError(f"Path {path!r} escapes the workspace")
            parts.pop()
        elif part not in ("", "."):
            parts.append(part)
    return "/".join(parts) or "."


class Sandbox(Protocol):
    """A disposable place to run untrusted code against a copy of a repo snapshot.

    Paths are workspace-relative. ``exec`` takes an argv list, never a shell string.
    """

    pytest_command: list[str]

    def exec(self, cmd: Sequence[str], *, timeout: float = 120.0) -> ExecResult: ...

    def read_file(self, path: str) -> str: ...

    def write_file(self, path: str, content: str) -> None: ...

    def list_dir(self, path: str = ".") -> list[str]: ...

    def apply_patch(self, patch: str) -> None:
        """Apply a unified diff (``git apply`` semantics); raises ``SandboxError`` on failure."""
        ...

    def destroy(self) -> None: ...

    def __enter__(self) -> Self: ...

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None: ...


class SandboxProvider(Protocol):
    """Opens a fresh sandbox holding a copy of the snapshot of ``repo`` at ``commit``."""

    def open(self, repo: str, commit: str, snapshot: Path) -> Sandbox: ...
