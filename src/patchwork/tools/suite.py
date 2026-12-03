"""Run a whole pytest suite and read per-test results from its JUnit XML.

Used by the fix stage (did the patch break existing tests?) and by the evaluator. Results come
from a file written by the code under test, so they are only as trustworthy as that code; see
ADR 0013 for what that means for the evaluator.
"""

from __future__ import annotations

import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field

from patchwork.sandbox import Sandbox, SandboxError
from patchwork.tools.outcome import TestOutcome, classify_pytest

JUNIT_FILE = ".patchwork-junit.xml"
MAX_JUNIT_BYTES = 20_000_000

TestStatus = str  # "passed" | "failed" | "skipped"


@dataclass
class SuiteRun:
    outcome: TestOutcome
    results: dict[str, TestStatus] = field(default_factory=dict)  # test id -> status
    output: str = ""
    parsed: bool = False  # False if the XML was missing or unreadable
    duration_s: float = 0.0  # wall-clock time of the pytest run

    @property
    def passed_ids(self) -> set[str]:
        return {t for t, s in self.results.items() if s == "passed"}


def parse_junit(xml_text: str) -> dict[str, TestStatus]:
    """Map ``<classname>::<name>`` to passed/failed/skipped. Raises ``ValueError`` if invalid."""
    if len(xml_text) > MAX_JUNIT_BYTES:
        raise ValueError("junit file too large")
    if "<!DOCTYPE" in xml_text or "<!ENTITY" in xml_text:
        raise ValueError("junit xml with a DTD or entities is refused")
    try:
        root = ET.fromstring(xml_text)
    except (ET.ParseError, RecursionError) as exc:
        raise ValueError(f"invalid junit xml: {exc}") from exc
    out: dict[str, TestStatus] = {}
    for case in root.iter("testcase"):
        name = f"{case.get('classname', '')}::{case.get('name', '')}"
        children = {c.tag for c in case}
        if out.get(name) == "failed":
            continue  # duplicate ids: a failure is never masked by a later pass
        if children & {"failure", "error"}:
            out[name] = "failed"
        elif "skipped" in children:
            out[name] = "skipped"
        else:
            out[name] = "passed"
    return out


def run_suite(
    sandbox: Sandbox, targets: list[str] | None = None, *, timeout: float = 600.0
) -> SuiteRun:
    """Run ``targets`` (default: everything pytest finds) and collect per-test results."""
    cmd = [
        *sandbox.pytest_command,
        "-q",
        "--no-header",
        "-p",
        "no:cacheprovider",
        # One module that fails to import must not hide every other module's results (ADR 0014).
        "--continue-on-collection-errors",
        f"--junitxml={JUNIT_FILE}",
    ]
    if targets:
        cmd += ["--", *targets]
    sandbox.exec(["rm", "-f", JUNIT_FILE], timeout=30)  # never read a stale file
    start = time.monotonic()
    res = sandbox.exec(cmd, timeout=timeout)
    run = SuiteRun(
        classify_pytest(res), output=res.output, duration_s=round(time.monotonic() - start, 2)
    )
    try:
        run.results = parse_junit(sandbox.read_file(JUNIT_FILE))
        run.parsed = True
    except ValueError, FileNotFoundError, SandboxError:
        pass  # a crashed or timed-out run leaves no usable XML; the outcome still says so
    return run


def regressions(
    baseline: SuiteRun, current: SuiteRun, *, ignore: set[str] | None = None
) -> list[str]:
    """Tests that passed before and do not pass now, plus markers when a run is unreadable.

    A suite that ran but left no readable results cannot be compared, so it is reported as a
    regression marker instead of passing silently.
    """
    ignore = ignore or set()
    if not current.parsed:
        return [f"<the suite left no readable results (outcome: {current.outcome})>"]
    return sorted(
        t for t in baseline.passed_ids - ignore if current.results.get(t, "missing") != "passed"
    )
