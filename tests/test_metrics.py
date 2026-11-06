import pytest

from patchwork.eval.metrics import hit_at_k, label_accuracy, mean


def test_label_accuracy_ignores_unlabeled():
    pairs = [("bug", "bug"), ("bug", "feature"), ("bug", None)]
    assert label_accuracy(pairs) == pytest.approx(0.5)


def test_label_accuracy_without_gold_is_none():
    assert label_accuracy([("bug", None)]) is None


def test_hit_at_k():
    ranked = ["a.py", "b.py", "c.py"]
    assert hit_at_k(ranked, ["c.py"], 3)
    assert not hit_at_k(ranked, ["c.py"], 2)
    assert hit_at_k(ranked, ["x.py", "a.py"], 1)


def test_mean():
    assert mean([True, False]) == 0.5
    assert mean([]) is None
