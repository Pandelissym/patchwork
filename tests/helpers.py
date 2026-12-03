"""Scripted-model helpers shared by the stage and orchestrator tests."""

from patchwork.llm import LLMResponse, ToolCall, Usage

REPRO_TEST = (
    "from widgets.parser import parse_option\n\n\n"
    "def test_value_with_equals():\n    assert parse_option('a=b=c') == ['a', 'b=c']\n"
)
EXISTING_TEST = (
    "from widgets.parser import parse_option\n\n\n"
    "def test_plain_pair():\n    assert parse_option('a=b') == ['a', 'b']\n"
)
GOOD_EDIT = {
    "path": "src/widgets/parser.py",
    "old_string": "raw.split('=')",
    "new_string": "raw.split('=', 1)",
}
BAD_EDIT = {  # fixes the repro test, breaks test_plain_pair
    "path": "src/widgets/parser.py",
    "old_string": "    return raw.split('=')",
    "new_string": "    return ['a', 'b=c'] if raw == 'a=b=c' else raw",
}
FIXED_PARSER = "def parse_option(raw):\n    return raw.split('=', 1)\n"


def call(name, call_id="c", **arguments):
    return ToolCall(id=call_id, name=name, arguments=arguments)


def reply(*calls, text="", cost=0.01):
    return LLMResponse(
        model="m",
        text=text,
        tool_calls=list(calls),
        usage=Usage(tokens_in=100, tokens_out=10, cost_usd=cost),
    )
