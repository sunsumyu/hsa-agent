import os

if os.environ.get("MINI_STARTER") == "v07":
    from . import starter as lab
else:
    from . import solution as lab


def test_recheck():
    memory = set()
    lab.remember(memory, {"status": "done", "trace": "SELECT 1"})
    assert not memory
    lab.remember(memory, {"status": "done", "trace": lab.TEMPLATE})
    assert memory == {lab.TEMPLATE}
    assert lab.fuse(["B", "A"], ["A"]) == ["A", "B"]
    assert lab.fuse([], ["B"]) == ["B"]


def test_unfinished_and_duplicate_experiences():
    memory = set()
    lab.remember(memory, {"status": "pending", "trace": lab.TEMPLATE})
    lab.remember(memory, {"status": "done"})
    assert not memory
    for _ in range(2):
        lab.remember(memory, {"status": "done", "trace": lab.TEMPLATE})
    assert memory == {lab.TEMPLATE}


def test_degraded_rankings():
    # Counting B twice in one ranking would place it above A.
    assert lab.fuse(["B", "B", "A"], ["A"]) == ["A", "B"]
    assert lab.fuse([], ["A"]) == ["A"]
    assert lab.fuse([], []) == []
