import os

if os.environ.get("MINI_STARTER") == "v01":
    from . import starter as lab
else:
    from . import solution as lab


def test_duplicate_total():
    assert lab.demo() == (6440, 3, 3220)


def test_empty_and_reordered():
    assert lab.reconcile([]) == (0, 0)
    assert lab.reconcile(reversed(lab.rows())) == (3, 3220)


def test_details_without_summary():
    assert lab.reconcile(lab.rows()[:3]) == (3, 3220)


def test_new_detail_after_stale_summary():
    records = lab.rows()
    records.append({"kind": "detail", "id": "P004", "qty": 1, "cents": 80})
    assert lab.reconcile(records) == (4, 3300)
