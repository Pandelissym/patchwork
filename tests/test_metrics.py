from patchwork.eval.metrics import hit_at_k, mean


def test_hit_at_k():
    ranked = ["a.py", "b.py", "c.py"]
    assert hit_at_k(ranked, ["c.py"], 3)
    assert not hit_at_k(ranked, ["c.py"], 2)
    assert hit_at_k(ranked, ["x.py", "a.py"], 1)


def test_mean():
    assert mean([True, False]) == 0.5
    assert mean([]) is None
