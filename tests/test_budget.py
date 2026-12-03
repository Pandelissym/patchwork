import pytest

from patchwork.budget import Budget, BudgetExceeded
from patchwork.llm import Usage


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def test_defaults_match_the_proposal():
    b = Budget()
    assert (b.max_steps, b.max_cost_usd) == (40, 2.0)


def test_steps_are_a_hard_limit_checked_before_the_call():
    b = Budget(max_steps=2)
    for _ in range(2):
        b.check()
        b.step()
    with pytest.raises(BudgetExceeded) as exc:
        b.check()
    assert exc.value.kind == "steps"
    b.check(include_steps=False)  # the response to the last call may still be acted on


def test_cost_tokens_and_time_limits():
    clock = Clock()
    b = Budget(max_cost_usd=1.0, max_tokens=1000, max_seconds=60, max_steps=None, clock=clock)
    b.check()
    b.charge(Usage(tokens_in=400, tokens_out=100, cost_usd=0.4))
    b.check()
    b.charge(Usage(tokens_in=400, tokens_out=100, cost_usd=0.3))
    with pytest.raises(BudgetExceeded) as exc:
        b.check()
    assert exc.value.kind == "tokens"
    clock.t = 61
    assert b.exceeded().kind in ("tokens", "time")
    b2 = Budget(max_cost_usd=0.5, max_tokens=None, max_seconds=None, max_steps=None)
    b2.charge(Usage(cost_usd=0.5))
    assert b2.exceeded().kind == "cost"


def test_none_disables_a_limit_and_snapshot_reports_use():
    b = Budget(max_steps=None, max_cost_usd=None, max_tokens=None, max_seconds=None)
    b.step()
    b.charge(Usage(tokens_in=5, tokens_out=6, cost_usd=100))
    b.check()
    snap = b.snapshot()
    assert snap["steps"] == 1 and snap["tokens_in"] == 5 and snap["cost_usd"] == 100
