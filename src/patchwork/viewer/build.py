"""Load a run directory and render it as one self-contained ``viewer.html``.

Trace events are read as raw JSON, not through ``TraceEvent``, so fields added by later phases
(diffs, test output, new event kinds) reach the page untouched.
"""

from __future__ import annotations

import html
import json
from importlib import resources
from pathlib import Path
from typing import Any

VIEWER_FILE = "viewer.html"
_REQUIRED = ("run_id", "config", "metrics", "issues")
_TITLE_MARK = "__PATCHWORK_TITLE__"
_DATA_MARK = "__PATCHWORK_DATA__"


class RunLoadError(Exception):
    """The run directory is missing or malformed; the message says what to fix."""


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise RunLoadError(f"Cannot read {path}: {exc.strerror or exc}") from exc
    except ValueError as exc:  # JSONDecodeError and UnicodeDecodeError
        raise RunLoadError(f"{path} is not valid JSON: {exc}") from exc


def _read_trace(path: Path, warnings: list[str]) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        warnings.append(f"{path.name}: unreadable ({exc})")
        return events
    for n, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except ValueError:
            warnings.append(f"{path.name}:{n}: skipped, not valid JSON")
            continue
        if not isinstance(event, dict):
            warnings.append(f"{path.name}:{n}: skipped, not a JSON object")
            continue
        events.append(event)
    return events


def load_run(run_dir: Path) -> dict[str, Any]:
    """Return ``{"results", "traces", "warnings"}`` for a run directory, or raise RunLoadError."""
    if not run_dir.is_dir():
        raise RunLoadError(f"{run_dir} is not a directory")
    results_path = run_dir / "results.json"
    if not results_path.is_file():
        raise RunLoadError(f"No results.json in {run_dir}; is this a run directory?")
    results = _read_json(results_path)
    if not isinstance(results, dict):
        raise RunLoadError(f"{results_path} must contain a JSON object")
    missing = [k for k in _REQUIRED if k not in results]
    if missing:
        raise RunLoadError(f"{results_path} is missing: {', '.join(missing)}")
    if not isinstance(results["issues"], list) or not all(
        isinstance(i, dict) and isinstance(i.get("id"), str) for i in results["issues"]
    ):
        raise RunLoadError(f"{results_path}: 'issues' must be a list of objects with a string id")

    warnings: list[str] = []
    traces: dict[str, list[dict[str, Any]]] = {}
    traces_dir = (run_dir / "traces").resolve()
    for issue in results["issues"]:
        path = (traces_dir / f"{issue['id']}.jsonl").resolve()
        if path.parent != traces_dir:  # ids come from a file; never follow them out of traces/
            warnings.append(f"{issue['id']}: id is not a safe file name, trace skipped")
        elif not path.is_file():
            warnings.append(f"{issue['id']}: no trace file")
        else:
            traces[issue["id"]] = _read_trace(path, warnings)
    return {"results": results, "traces": traces, "warnings": warnings}


def _embed_json(data: Any) -> str:
    """JSON safe inside a ``<script>`` element: no ``<`` (so no ``</script>`` or ``<!--``)."""
    # ensure_ascii escapes every non-ASCII character, including U+2028/2029 line separators.
    try:
        text = json.dumps(data, ensure_ascii=True, separators=(",", ":"), allow_nan=False)
    except ValueError as exc:  # NaN/Infinity parse in Python but not in JavaScript
        raise RunLoadError(f"run data contains NaN or Infinity, which JSON forbids: {exc}") from exc
    return text.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")


def render_html(data: dict[str, Any]) -> str:
    template = resources.files("patchwork.viewer").joinpath("template.html").read_text("utf-8")
    raw_title = html.escape(f"patchwork run {data['results']['run_id']}")
    title = raw_title.encode("ascii", "xmlcharrefreplace").decode("ascii")
    # Split on the trusted template first, so neither the title nor the data is re-scanned.
    head, _, tail = template.partition(_DATA_MARK)
    return head.replace(_TITLE_MARK, title) + _embed_json(data) + tail


def build_viewer(run_dir: Path) -> Path:
    out = run_dir / VIEWER_FILE
    out.write_text(render_html(load_run(run_dir)), encoding="utf-8")
    return out
