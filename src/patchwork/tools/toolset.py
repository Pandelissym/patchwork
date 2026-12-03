"""Agent tools: JSON-schema definitions plus their implementation over a ``Sandbox``.

Every call returns text for the model, never raises, and is logged as a ``tool_call`` trace event.
Errors go back to the model as readable messages so it can correct itself.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from patchwork.sandbox import ExecResult, PathEscapeError, Sandbox, SandboxError, normalize_path
from patchwork.tools.diff import diff_files
from patchwork.tools.retry import retry
from patchwork.trace import TraceWriter

MAX_OUTPUT_CHARS = 8000
DEFAULT_READ_LINES = 400
MAX_SEARCH_LINES = 60

# Used when ripgrep is not installed in the sandbox. Arguments arrive via argv, never interpolated.
PY_SEARCH_SCRIPT = r"""
import fnmatch, os, re, sys
pattern, root, glob, ignore_case, limit = sys.argv[1:6]
flags = re.IGNORECASE if ignore_case == "1" else 0
try:
    rx = re.compile(pattern, flags)
except re.error as exc:
    print("invalid regex: %s" % exc, file=sys.stderr)
    sys.exit(2)
skip = {".git", "node_modules", "__pycache__", ".venv", ".tox", ".mypy_cache", ".pytest_cache"}
found = 0
paths = [root] if os.path.isfile(root) else []
if not paths:
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in skip)
        paths += [os.path.join(dirpath, f) for f in sorted(filenames)]
for path in paths:
    if glob and not fnmatch.fnmatch(os.path.basename(path), glob):
        continue
    try:
        with open(path, encoding="utf-8") as fh:
            for no, line in enumerate(fh, 1):
                if rx.search(line):
                    print("%s:%d:%s" % (os.path.relpath(path), no, line.rstrip()[:200]))
                    found += 1
                    if found >= int(limit):
                        sys.exit(0)
    except (UnicodeDecodeError, OSError):
        continue
sys.exit(0 if found else 1)
"""


class ToolError(Exception):
    """A problem the model can fix by calling the tool differently."""


class TransientToolError(Exception):
    """A failure that is worth retrying unchanged (a flaky sandbox call, not a model mistake)."""


@dataclass(frozen=True)
class ToolResult:
    text: str
    is_error: bool = False


@dataclass(frozen=True)
class WriteRecord:
    """One file change made by a tool call: ``before`` is ``None`` for a new file."""

    path: str
    before: str | None
    after: str


Observer = Callable[[str, dict[str, Any], ToolResult, list[WriteRecord]], None]


def truncate(text: str, limit: int = MAX_OUTPUT_CHARS, *, keep_tail: float = 0.4) -> str:
    """Shorten ``text`` to about ``limit`` chars, keeping the head and the tail."""
    if len(text) <= limit:
        return text
    tail = int(limit * keep_tail)
    head = limit - tail
    dropped = len(text) - limit
    return f"{text[:head]}\n[... {dropped} characters truncated ...]\n{text[len(text) - tail :]}"


def _schema(properties: dict[str, dict[str, Any]], required: list[str]) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": properties,
        "required": required,
        "additionalProperties": False,
    }


_PATH = {"type": "string", "description": "Path relative to the repo root."}

TOOL_SPECS: dict[str, dict[str, Any]] = {
    "read_file": {
        "description": "Read a text file with line numbers. Long files are returned in windows.",
        "parameters": _schema(
            {
                "path": _PATH,
                "start_line": {"type": "integer", "description": "First line (1-based)."},
                "end_line": {"type": "integer", "description": "Last line, inclusive."},
            },
            ["path"],
        ),
    },
    "list_dir": {
        "description": "List the entries of a directory (directories end with '/').",
        "parameters": _schema({"path": _PATH}, []),
    },
    "search": {
        "description": (
            "Regex search over file contents (ripgrep style). Returns path:line:text matches."
        ),
        "parameters": _schema(
            {
                "pattern": {"type": "string", "description": "Regular expression."},
                "path": {"type": "string", "description": "File or directory; default repo root."},
                "glob": {"type": "string", "description": "File name glob, e.g. '*.py'."},
                "ignore_case": {"type": "boolean"},
            },
            ["pattern"],
        ),
    },
    "write_file": {
        "description": "Create or overwrite a file with the given content.",
        "parameters": _schema(
            {"path": _PATH, "content": {"type": "string", "description": "Full file content."}},
            ["path", "content"],
        ),
    },
    "edit_file": {
        "description": "Replace one exact occurrence of old_string with new_string in a file.",
        "parameters": _schema(
            {
                "path": _PATH,
                "old_string": {"type": "string", "description": "Text to replace; must be unique."},
                "new_string": {"type": "string"},
                "replace_all": {"type": "boolean", "description": "Replace every occurrence."},
            },
            ["path", "old_string", "new_string"],
        ),
    },
    "run_tests": {
        "description": (
            "Run pytest in the sandbox. Give a file, directory or node id (file.py::test_name); "
            "with no path the whole suite runs."
        ),
        "parameters": _schema(
            {
                "path": {"type": "string", "description": "File, directory or pytest node id."},
                "keyword": {"type": "string", "description": "pytest -k expression."},
            },
            [],
        ),
    },
}

_TYPES = {"string": str, "integer": int, "boolean": bool}


def validate_schema(name: str, schema: dict[str, Any], args: Any) -> None:
    """Check ``args`` against a flat object schema; raises ``ToolError`` with a clear message."""
    if not isinstance(args, dict):
        raise ToolError(f"{name}: arguments must be a JSON object")
    props = schema["properties"]
    for key in schema["required"]:
        if key not in args:
            raise ToolError(f"{name}: missing required argument '{key}'")
    for key, value in args.items():
        if key not in props:
            raise ToolError(f"{name}: unknown argument '{key}'; expected {sorted(props)}")
        expected = _TYPES[props[key]["type"]]
        if not isinstance(value, expected) or (expected is int and isinstance(value, bool)):
            raise ToolError(f"{name}: argument '{key}' must be of type {props[key]['type']}")
        if "enum" in props[key] and value not in props[key]["enum"]:
            raise ToolError(f"{name}: argument '{key}' must be one of {props[key]['enum']}")


def validate_arguments(name: str, args: dict[str, Any]) -> None:
    validate_schema(name, TOOL_SPECS[name]["parameters"], args)


class ToolSet:
    """The tools one agent stage may use, bound to one sandbox and one trace."""

    def __init__(
        self,
        sandbox: Sandbox,
        trace: TraceWriter,
        stage: str,
        *,
        names: tuple[str, ...] = tuple(TOOL_SPECS),
        can_write: Callable[[str], bool] | None = None,
        write_hint: str = "",
        test_timeout: float = 120.0,
        max_output_chars: int = MAX_OUTPUT_CHARS,
        observer: Observer | None = None,
        retries: int = 3,
        retry_delay: float = 0.5,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.sandbox = sandbox
        self.trace = trace
        self.stage = stage
        self.names = names
        self._can_write = can_write
        self._write_hint = write_hint
        self._test_timeout = test_timeout
        self._limit = max_output_chars
        self._observer = observer
        self._retries = retries
        self._retry_delay = retry_delay
        self._sleep = sleep
        self.written: dict[str, str] = {}  # path -> last content this toolset wrote
        self.originals: dict[str, str | None] = {}  # path -> content before the first write
        self.last_test_run: ExecResult | None = None
        self._writes: list[WriteRecord] = []

    def diff(self, paths: Callable[[str], bool] | None = None) -> str:
        """Unified diff of everything written (optionally only the paths ``paths`` accepts)."""
        current = {p: c for p, c in self.written.items() if paths is None or paths(p)}
        return diff_files(self.originals, current)

    def specs(self) -> list[dict[str, Any]]:
        return [{"name": n, **TOOL_SPECS[n]} for n in self.names]

    def call(self, name: str, arguments: dict[str, Any]) -> ToolResult:
        """Run a tool. Never raises for tool problems; the observer may raise (loop detection)."""
        start = time.perf_counter()
        retried = 0
        self._writes = []

        def count_retry(n: int, exc: BaseException) -> None:
            nonlocal retried
            retried = n

        try:
            if name not in self.names:
                raise ToolError(f"Unknown tool '{name}'. Available: {', '.join(self.names)}")
            validate_arguments(name, arguments)
            impl = getattr(self, f"_{name}")
            text = retry(
                lambda: impl(**arguments),
                retry_on=(SandboxError, TransientToolError),
                never_retry=(PathEscapeError,),
                attempts=self._retries,
                base_delay=self._retry_delay,
                sleep=self._sleep,
                on_retry=count_retry,
            )
            result = ToolResult(truncate(text, self._limit))
        except ToolError as exc:
            result = ToolResult(str(exc), True)
        except PathEscapeError as exc:
            result = ToolResult(f"{exc}. Paths must stay inside the repository.", True)
        except (SandboxError, TransientToolError) as exc:
            result = ToolResult(
                f"The sandbox failed ({exc}) even after {self._retries} attempts; "
                "this is not caused by your arguments.",
                True,
            )
        except Exception as exc:  # a tool bug must not end the run; the model sees it
            result = ToolResult(f"Internal tool error: {type(exc).__name__}: {exc}", True)
        extra = {"retries": retried} if retried else {}
        self.trace.emit(
            self.stage,
            "tool_call",
            tool=name,
            args=arguments,
            result=result.text,
            is_error=result.is_error,
            duration_ms=(time.perf_counter() - start) * 1000,
            **extra,
        )
        if self._observer is not None:
            self._observer(name, arguments, result, list(self._writes))
        return result

    def _record_write(self, rel: str, before: str | None, after: str) -> None:
        self.originals.setdefault(rel, before)
        self.written[rel] = after
        self._writes.append(WriteRecord(rel, before, after))

    # -- implementations ---------------------------------------------------------------------

    def _read_file(self, path: str, start_line: int = 1, end_line: int | None = None) -> str:
        rel = normalize_path(path)
        try:
            text = self.sandbox.read_file(rel)
        except (FileNotFoundError, IsADirectoryError, SandboxError) as exc:
            raise ToolError(
                f"Cannot read '{rel}': {exc}. Use list_dir to see what exists."
            ) from exc
        lines = text.splitlines()
        start = max(start_line, 1)
        end = min(end_line if end_line is not None else start + DEFAULT_READ_LINES - 1, len(lines))
        if start > len(lines) and lines:
            raise ToolError(f"'{rel}' has only {len(lines)} lines")
        body = "\n".join(f"{n}\t{lines[n - 1]}" for n in range(start, end + 1))
        note = f"\n[showing lines {start}-{end} of {len(lines)}]" if end < len(lines) else ""
        return body + note

    def _list_dir(self, path: str = ".") -> str:
        rel = normalize_path(path)
        try:
            entries = self.sandbox.list_dir(rel)
        except (FileNotFoundError, NotADirectoryError, SandboxError) as exc:
            raise ToolError(f"Cannot list '{rel}': {exc}") from exc
        return "\n".join(entries) or "(empty directory)"

    def _search(
        self, pattern: str, path: str = ".", glob: str = "", ignore_case: bool = False
    ) -> str:
        rel = normalize_path(path)
        rg = ["rg", "--line-number", "--no-heading", "--color", "never", "--max-columns", "200"]
        if ignore_case:
            rg.append("--ignore-case")
        if glob:
            rg += ["--glob", glob]
        res = self.sandbox.exec([*rg, "--regexp", pattern, "--", rel], timeout=60)
        if res.exit_code in (126, 127):  # ripgrep is not installed: use the Python fallback
            py = self.sandbox.pytest_command[0]  # the sandbox's own interpreter
            res = self.sandbox.exec(
                [
                    py,
                    "-c",
                    PY_SEARCH_SCRIPT,
                    pattern,
                    rel,
                    glob,
                    "1" if ignore_case else "0",
                    "200",
                ],
                timeout=60,
            )
        if res.exit_code == 1 and not res.stdout:
            return "No matches."
        if res.exit_code not in (0, 1):
            raise ToolError(f"search failed: {res.output.strip()[:500]}")
        lines = res.stdout.splitlines()
        text = "\n".join(lines[:MAX_SEARCH_LINES])
        if len(lines) > MAX_SEARCH_LINES:
            text += f"\n[... {len(lines) - MAX_SEARCH_LINES} more matches; narrow the search ...]"
        return text

    def _check_writable(self, rel: str) -> None:
        if self._can_write is not None and not self._can_write(rel):
            raise ToolError(f"Writing '{rel}' is not allowed. {self._write_hint}".strip())

    def _existing_content(self, rel: str) -> str | None:
        """Current content, or ``None`` if the file does not exist (a read error is not that)."""
        probe = self.sandbox.exec(["test", "-e", rel], timeout=30)
        if probe.timed_out or probe.exit_code not in (0, 1):
            raise TransientToolError(f"could not check whether {rel} exists")
        if probe.exit_code == 1:
            return None
        return self.sandbox.read_file(rel)

    def _write_file(self, path: str, content: str) -> str:
        rel = normalize_path(path)
        self._check_writable(rel)
        before = self._existing_content(rel)
        self.sandbox.write_file(rel, content)
        self._record_write(rel, before, content)
        return f"Wrote {len(content)} characters to {rel}."

    def _edit_file(
        self, path: str, old_string: str, new_string: str, replace_all: bool = False
    ) -> str:
        rel = normalize_path(path)
        self._check_writable(rel)
        if not old_string:
            raise ToolError("old_string must not be empty; use write_file to create a file")
        try:
            text = self.sandbox.read_file(rel)
        except (FileNotFoundError, SandboxError) as exc:
            raise ToolError(f"Cannot edit '{rel}': {exc}") from exc
        count = text.count(old_string)
        if count == 0:
            raise ToolError(
                f"old_string was not found in {rel}. Read the file and copy it exactly."
            )
        if count > 1 and not replace_all:
            raise ToolError(
                f"old_string occurs {count} times in {rel}; add context to make it unique "
                "or set replace_all."
            )
        updated = text.replace(old_string, new_string)
        self.sandbox.write_file(rel, updated)
        self._record_write(rel, text, updated)
        return f"Edited {rel} ({count} replacement{'s' if count != 1 else ''})."

    def _run_tests(self, path: str = "", keyword: str = "") -> str:
        cmd = [*self.sandbox.pytest_command, "-q", "--no-header", "-p", "no:cacheprovider"]
        if keyword:
            cmd += ["-k", keyword]
        if path:
            target, sep, node = path.partition("::")
            rel = normalize_path(target)
            if rel.startswith("-"):
                raise ToolError("path must not start with '-'")
            cmd += ["--", rel + sep + node]
        res = self.sandbox.exec(cmd, timeout=self._test_timeout)
        self.last_test_run = res
        header = (
            f"TIMED OUT after {self._test_timeout:.0f}s"
            if res.timed_out
            else f"exit code {res.exit_code}"
        )
        return f"{header}\n{truncate(res.output.strip(), self._limit, keep_tail=0.7)}"
