import os

import pytest

if os.environ.get("MINI_STARTER") == "v09":
    from . import starter as lab
else:
    from . import solution as lab


def test_regression():
    assert lab.evaluate(lab.plan, lab.CASES) == []
    assert lab.evaluate(lambda q: "total", lab.CASES) == ["天气", "再算一次"]
    report, elapsed = lab.timed_report()
    assert report["cents"] == 3220 and elapsed >= 0


def test_empty_suite_cannot_pass():
    with pytest.raises(ValueError, match="评测集为空"):
        lab.evaluate(lab.plan, iter(()))
