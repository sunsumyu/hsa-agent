import os

if os.environ.get("MINI_STARTER") == "v05":
    from . import starter as lab
else:
    from . import solution as lab


import pytest


def test_schema_and_predicate():
    assert len(lab.query(lab.generate("费用合计"))) == 3
    assert lab.generate("费用明细") is None
    for sql in ["SELECT id FROM claims", lab.TEMPLATE.replace("detail", "summary"),
                lab.TEMPLATE + "; SELECT 1", "SELECT ("]:
        with pytest.raises(ValueError):
            lab.query(sql)
