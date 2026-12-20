import os

if os.environ.get("MINI_STARTER") == "v10":
    from . import starter as lab
else:
    from . import solution as lab


import pytest


def test_plugins():
    assert lab.dispatch("医保") == {"status": "done", "count": 3, "cents": 3220}
    assert lab.dispatch("财务") == 2100
    assert lab.dispatch("法律") is True
    with pytest.raises(ValueError):
        lab.dispatch("未知")


def test_legal_sources():
    assert lab.legal("L2", "五日内提交")
    assert not lab.legal("L1", "五日内提交")
    assert not lab.legal("L2", "五日内提交", ("L1",))


def test_expenses_reject_conflicting_amounts():
    with pytest.raises(ValueError, match="发票金额冲突"):
        lab.expenses([("F1", 1400), ("F1", 1500)])


def test_expenses_accept_duplicates_and_empty_input():
    assert lab.expenses(iter([("F2", 700), ("F1", 1400), ("F1", 1400)])) == 2100
    assert lab.expenses([]) == 0
