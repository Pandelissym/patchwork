from patchwork.dataset.split import assign_split


def test_split_is_deterministic():
    assert assign_split("pallets__click-1") == assign_split("pallets__click-1")


def test_split_fraction_is_roughly_thirty_percent():
    ids = [f"owner__repo-{n}" for n in range(2000)]
    share = sum(assign_split(i) == "test" for i in ids) / len(ids)
    assert 0.25 < share < 0.35
