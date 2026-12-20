import os

if os.environ.get("MINI_STARTER") == "v06":
    from . import starter as lab
else:
    from . import solution as lab


def test_budget_and_consent():
    assert lab.review(["SELECT 1"] * 2 + [lab.TEMPLATE], True) == {"status": "blocked"}
    assert lab.review([lab.TEMPLATE], False) == {"status": "pending"}
    result = lab.review(["SELECT 1", lab.TEMPLATE], True)
    assert lab.public(result) == {"status": "done", "count": 3, "cents": 3220}


def test_equal_amounts_and_empty():
    assert lab.reconcile([{"kind":"detail","cents":10}] * 2) == (2, 20)
    assert lab.reconcile([]) == (0, 0)


def test_debug_fields():
    assert lab.public({"status":"pending","debug":"hidden"}) == {"status":"pending"}


def test_public_rejects_invalid_shapes():
    assert lab.public({"status": "internal"}) == {}
    assert lab.public({"status": "pending", "count": 3, "cents": 3220}) == {"status": "pending"}
    assert lab.public({"status": "done", "count": 3, "cents": {"debug": "hidden"}}) == {}
    assert lab.public({"status": "done", "count": True, "cents": 3220}) == {}
    assert lab.public({"status": "done", "count": 0, "cents": 0}) == {
        "status": "done", "count": 0, "cents": 0,
    }
