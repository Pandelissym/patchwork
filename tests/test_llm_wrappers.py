import contextlib

from patchwork.llm import (
    CachingLLM,
    FakeLLM,
    LLMResponse,
    Message,
    MeteredLLM,
    RoutingLLM,
    Usage,
    request_key,
)


def resp(text="ok", cost=0.5, model="m"):
    return LLMResponse(
        model=model, text=text, usage=Usage(tokens_in=10, tokens_out=2, cost_usd=cost)
    )


MSGS = [Message(role="user", content="hi")]


def test_cache_replays_identical_calls_without_calling_the_provider(tmp_path):
    fake = FakeLLM([resp("first")])
    llm = CachingLLM(fake, tmp_path)
    a = llm.complete(MSGS, model="m", max_tokens=10)
    b = llm.complete(MSGS, model="m", max_tokens=10)  # FakeLLM has no second response
    assert a.text == b.text == "first" and len(fake.requests) == 1
    assert (llm.hits, llm.misses) == (1, 1)
    assert llm.saved_usd == 0.5 and b.usage.cost_usd == 0.5  # recorded cost is preserved


def test_cache_persists_across_instances_and_keys_on_every_input(tmp_path):
    CachingLLM(FakeLLM([resp("a")]), tmp_path).complete(MSGS, model="m")
    again = CachingLLM(FakeLLM([]), tmp_path)
    assert again.complete(MSGS, model="m").text == "a"
    for kwargs in (
        {"model": "other"},
        {"model": "m", "tools": [{"name": "t"}]},
        {"model": "m", "x": 1},
    ):
        fake = FakeLLM([resp("b")])
        assert CachingLLM(fake, tmp_path).complete(MSGS, **kwargs).text == "b"
        assert len(fake.requests) == 1  # a miss: something in the key differed
    other = [Message(role="user", content="different")]
    fake = FakeLLM([resp("c")])
    assert CachingLLM(fake, tmp_path).complete(other, model="m").text == "c"


def test_salt_keeps_repeats_independent(tmp_path):
    CachingLLM(FakeLLM([resp("rep0")]), tmp_path, salt="rep-0").complete(MSGS, model="m")
    fake = FakeLLM([resp("rep1")])
    assert CachingLLM(fake, tmp_path, salt="rep-1").complete(MSGS, model="m").text == "rep1"
    assert request_key(MSGS, model="m", tools=None, settings={}, salt="a") != request_key(
        MSGS, model="m", tools=None, settings={}, salt="b"
    )


def test_corrupt_entry_is_a_counted_miss_and_is_repaired(tmp_path):
    llm = CachingLLM(FakeLLM([resp("v1"), resp("v2")]), tmp_path)
    llm.complete(MSGS, model="m")
    (path,) = tmp_path.rglob("*.json")
    path.write_text("{truncated")
    assert llm.complete(MSGS, model="m").text == "v2"
    assert llm.corrupt == 1
    assert llm.complete(MSGS, model="m").text == "v2"  # repaired entry now hits


def test_errors_are_not_cached(tmp_path):
    class Boom:
        def complete(self, *a, **k):
            raise RuntimeError("down")

    llm = CachingLLM(Boom(), tmp_path)
    for _ in range(2):
        with contextlib.suppress(RuntimeError):
            llm.complete(MSGS, model="m")
    assert not list(tmp_path.rglob("*.json")) and llm.misses == 0


def test_routing_rewrites_roles_and_tallies_per_model():
    fake = FakeLLM([resp(cost=1.0), resp(cost=2.0), resp(cost=4.0)])
    llm = RoutingLLM(fake, {"cheap": "haiku", "strong": "sonnet"})
    llm.complete(MSGS, model="cheap")
    llm.complete(MSGS, model="strong")
    llm.complete(MSGS, model="claude-x")  # not a role: passes through
    assert [r["model"] for r in fake.requests] == ["haiku", "sonnet", "claude-x"]
    assert llm.by_model["haiku"].cost_usd == 1.0 and llm.by_model["sonnet"].cost_usd == 2.0
    assert llm.by_model["claude-x"].cost_usd == 4.0


def test_meter_counts_only_provider_calls_inside_a_cache(tmp_path):
    meter = MeteredLLM(FakeLLM([resp(cost=0.25)]))
    llm = CachingLLM(meter, tmp_path)
    llm.complete(MSGS, model="m")
    llm.complete(MSGS, model="m")
    assert meter.calls == 1 and meter.total_usd == 0.25


def test_unwritable_cache_does_not_lose_the_paid_response(tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("x")
    llm = CachingLLM(FakeLLM([resp("paid")]), blocker / "sub")  # cannot mkdir under a file
    assert llm.complete(MSGS, model="m").text == "paid" and llm.store_failures == 1


def test_meter_reports_running_total_after_each_paid_call():
    seen = []
    meter = MeteredLLM(FakeLLM([resp(cost=1.0), resp(cost=2.0)]), on_call=seen.append)
    meter.complete(MSGS, model="m")
    meter.complete(MSGS, model="m")
    assert seen == [1.0, 3.0]
