from patchwork.trace import TraceWriter, read_trace


def test_round_trip_and_step_counter(tmp_path):
    with TraceWriter(tmp_path, "run-1", "acme__widgets-1") as tw:
        tw.emit("localize", "stage_start")
        tw.emit("localize", "llm_call", model="m", tokens_in=10, tokens_out=2, cost_usd=0.01)
        tw.emit("localize", "stage_end", duration_ms=1.5)

    events = read_trace(tmp_path / "traces" / "acme__widgets-1.jsonl")
    assert [e.step for e in events] == [0, 1, 2]
    assert [e.kind for e in events] == ["stage_start", "llm_call", "stage_end"]
    assert events[1].tokens_in == 10
    assert events[1].cost_usd == 0.01
    assert all(e.run_id == "run-1" for e in events)


def test_appends_to_existing_trace(tmp_path):
    for _ in range(2):
        with TraceWriter(tmp_path, "r", "i") as tw:
            tw.emit("s", "result", result={"x": 1})
    assert len(read_trace(tmp_path / "traces" / "i.jsonl")) == 2
