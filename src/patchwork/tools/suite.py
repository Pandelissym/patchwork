"""Run a whole pytest suite and read per-test results from its JUnit XML.

Used by the fix stage (did the patch break existing tests?) and by the evaluator. Results come
from a file written by the code under test, so they are only as trustworthy as that code; see
ADR 0012 for what that means for the evaluator.
"""

from __future__ import annotations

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

    @property
    def passed_ids(self) -> set[str]:
        return {t for t, s in self.results.items() if s == "passed"}


def parse_junit(xml_text: str) -> dict[str, TestStatus]:
    """Map ``<classname>::<name>`` to passed/failed/skipped. Raises ``ValueError`` if invalid."""
    if len(xml_text) > MAX_JUNIT_BYTES:
        raise ValueError("junit file too large")
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        raise ValueError(f"invalid junit xml: {exc}") from exc
    out: dict[str, TestStatus] = {}
    for case in root.iter("testcase"):
        name = f"{case.get('classname', '')}::{case.get('name', '')}"
        children = {c.tag for c in case}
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
        f"--junitxml={JUNIT_FILE}",
    ]
    if targets:
        cmd += ["--", *targets]
    sandbox.exec(["rm", "-f", JUNIT_FILE], timeout=30)  # never read a stale file
    res = sandbox.exec(cmd, timeout=timeout)
    run = SuiteRun(classify_pytest(res), output=res.output)
    try:
        run.results = parse_junit(sandbox.read_file(JUNIT_FILE))
        run.parsed = True
    except ValueError, FileNotFoundError, SandboxError:
        pass  # a crashed or timed-out run leaves no usable XML; the outcome still says so
    return run


def regressions(
    baseline: SuiteRun, current: SuiteRun, *, ignore: set[str] | None = None
) -> list[str]:
    """Tests that passed before and do not pass now; plus a marker if the suite stopped running."""
    ignore = ignore or set()
    broken = sorted(
        t
        for t in baseline.passed_ids - ignore
        if current.results.get(t, "missing") != "passed" and current.parsed
    )
    if (
        not current.parsed
        and current.outcome != "passed"
        and baseline.outcome in ("passed", "failed")
    ):
        broken.append(f"<the suite did not run to completion: {current.outcome}>")
    return broken
