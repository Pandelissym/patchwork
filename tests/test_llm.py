import pytest

from patchwork.llm import FakeLLM, LLMResponse, Message, Usage


def test_fake_llm_replays_and_records():
    llm = FakeLLM([LLMResponse(model="m", text="bug", usage=Usage(tokens_in=5, tokens_out=1))])
    resp = llm.complete([Message(role="user", content="classify")], model="m", temperature=0)
    assert resp.text == "bug"
    assert llm.requests[0]["settings"] == {"temperature": 0}
    with pytest.raises(RuntimeError):
        llm.complete([], model="m")
