import json
import re
import shutil
from pathlib import Path

import pytest

from patchwork.cli import main
from patchwork.trace import TraceWriter
from patchwork.viewer import RunLoadError, build_viewer, load_run, render_html

FIXTURE = Path(__file__).parent / "fixtures" / "run"


@pytest.fixture
def run_dir(tmp_path: Path) -> Path:
    dest = tmp_path / "run"
    shutil.copytree(FIXTURE, dest)
    return dest


def _embedded(page: str) -> dict:
    m = re.search(r'<script type="application/json" id="run-data">(.*?)</script>', page, re.S)
    assert m, "data script missing"
    return json.loads(m.group(1))


def test_load_run_reads_results_traces_and_warns(run_dir):
    data = load_run(run_dir)
    assert data["results"]["run_id"] == "20260101-000000-fixture"
    assert len(data["traces"]["acme__widgets-1"]) == 7
    assert len(data["traces"]["acme__widgets-3"]) == 2  # bad line skipped
    assert any("acme__widgets-3.jsonl:3" in w for w in data["warnings"])
    assert any("acme__widgets-2: no trace file" in w for w in data["warnings"])


def test_unknown_kinds_and_extra_fields_survive(run_dir):
    events = load_run(run_dir)["traces"]["acme__widgets-1"]
    extra = events[-1]
    assert extra["kind"] == "budget_warning"
    assert extra["payload"] == {"left_usd": 0.5}


def test_build_viewer_is_self_contained(run_dir):
    out = build_viewer(run_dir)
    assert out == run_dir / "viewer.html"
    page = out.read_text()
    assert "__PATCHWORK_" not in page
    assert not re.search(r'(src|href)="https?://', page)
    assert "<link" not in page
    assert _embedded(page)["results"]["run_id"] == "20260101-000000-fixture"


def test_hostile_content_cannot_break_out_of_the_script(run_dir):
    page = build_viewer(run_dir).read_text()
    # Exactly the template's own two script elements; the fixture's </script> is neutralised.
    assert page.count("<script") == 2
    assert page.count("</script>") == 2
    assert "<!--" not in page
    prompt = _embedded(page)["traces"]["acme__widgets-1"][1]["prompt"][0]["content"]
    assert prompt == "Find the bug </script><script>alert(1)</script> <!-- x"


def test_hostile_run_id_title_and_separators(tmp_path):
    (tmp_path / "traces").mkdir()
    evil = '"><img src=x onerror=alert(1)></title><script>1</script>' + chr(0x2028)
    results = {"run_id": evil, "config": {}, "metrics": {}, "issues": []}
    (tmp_path / "results.json").write_text(json.dumps(results))
    page = render_html(load_run(tmp_path))
    assert "<img" not in page
    assert page.count("<script") == 2
    assert chr(0x2028) not in page
    assert _embedded(page)["results"]["run_id"] == evil


def test_data_containing_template_markers_is_not_substituted(tmp_path):
    results = {"run_id": "__PATCHWORK_DATA__", "config": {}, "metrics": {}, "issues": []}
    (tmp_path / "results.json").write_text(json.dumps(results))
    page = render_html(load_run(tmp_path))
    assert _embedded(page)["results"]["run_id"] == "__PATCHWORK_DATA__"


def test_template_never_uses_innerhtml():
    template = (
        Path(__file__).parents[1] / "src" / "patchwork" / "viewer" / "template.html"
    ).read_text()
    for banned in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval("):
        assert banned not in template


def test_unsafe_issue_id_does_not_escape_traces_dir(tmp_path):
    secret = tmp_path / "secret.jsonl"
    secret.write_text('{"kind":"result","result":"leak"}\n')
    run = tmp_path / "run"
    (run / "traces").mkdir(parents=True)
    issue = {"id": "../secret"}
    results = {"run_id": "r", "config": {}, "metrics": {}, "issues": [issue]}
    (run / "results.json").write_text(json.dumps(results))
    data = load_run(run)
    assert data["traces"] == {}
    assert any("not a safe file name" in w for w in data["warnings"])


@pytest.mark.parametrize(
    ("content", "message"),
    [
        (None, "No results.json"),
        ("{nope", "not valid JSON"),
        ("[]", "must contain a JSON object"),
        ('{"run_id": "r"}', "missing: config, metrics, issues"),
        ('{"run_id":"r","config":{},"metrics":{},"issues":[1]}', "list of objects"),
    ],
)
def test_load_errors_are_clear(tmp_path, content, message):
    if content is not None:
        (tmp_path / "results.json").write_text(content)
    with pytest.raises(RunLoadError, match=message):
        load_run(tmp_path)


def test_nan_in_results_is_a_clear_error(tmp_path, capsys):
    text = '{"run_id":"r","config":{},"metrics":{"cost":NaN},"issues":[]}'
    (tmp_path / "results.json").write_text(text)
    with pytest.raises(RunLoadError, match="NaN"):
        render_html(load_run(tmp_path))
    assert main(["view", str(tmp_path)]) == 2


def test_missing_directory(tmp_path):
    with pytest.raises(RunLoadError, match="not a directory"):
        load_run(tmp_path / "nope")


def test_view_command(run_dir, capsys):
    assert main(["view", str(run_dir)]) == 0
    assert (run_dir / "viewer.html").exists()
    assert "viewer.html" in capsys.readouterr().out


def test_view_command_reports_errors(tmp_path, capsys):
    assert main(["view", str(tmp_path)]) == 2
    assert "No results.json" in capsys.readouterr().err


def test_viewer_handles_real_trace_writer_output(tmp_path):
    results = {
        "run_id": "r",
        "config": {},
        "metrics": {},
        "issues": [{"id": "a__b-1", "repo": "a/b", "split": "dev"}],
    }
    (tmp_path / "results.json").write_text(json.dumps(results))
    with TraceWriter(tmp_path, "r", "a__b-1") as trace:
        trace.emit("localize", "stage_start")
        trace.emit("localize", "llm_call", model="m", prompt="p", tokens_in=1, cost_usd=0.1)
    events = load_run(tmp_path)["traces"]["a__b-1"]
    assert [e["kind"] for e in events] == ["stage_start", "llm_call"]


def test_viewer_carries_end_to_end_outcomes_and_escalation_events(run_dir):
    results = json.loads((run_dir / "results.json").read_text())
    results["issues"][0] |= {
        "solved": True,
        "outcome": {
            "kind": "escalation",
            "patch": None,
            "escalation": {"reason": "loop_detected", "summary": "</script> stuck", "evidence": {}},
        },
        "resolution": {"evaluable": True, "resolved": False, "reason": "no patch"},
    }
    (run_dir / "results.json").write_text(json.dumps(results))
    with TraceWriter(run_dir, "r", "acme__widgets-1") as trace:
        trace.emit("escalate", "escalation", result={"reason": "loop_detected"})
    page = build_viewer(run_dir).read_text()
    data = _embedded(page)
    assert data["results"]["issues"][0]["outcome"]["escalation"]["reason"] == "loop_detected"
    assert any(e["kind"] == "escalation" for e in data["traces"]["acme__widgets-1"])
    assert "</script> stuck" not in page  # untrusted text cannot close the data script
    assert '"escalated"' in page and "unresolved" in page
