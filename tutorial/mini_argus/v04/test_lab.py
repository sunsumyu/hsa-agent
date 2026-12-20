import os

if os.environ.get("MINI_STARTER") == "v04":
    from . import starter as lab
else:
    from . import solution as lab


def test_context():
    assert lab.run("再算一次", "费用合计")["result"] == (3, 3220)
    assert lab.run("再算一次") == {"action": "clarify"}
    assert lab.plan("天气", "费用合计") == "clarify"


def test_explicit_request_after_topic_change():
    assert lab.run("费用合计", "天气") == {"action": "total", "result": (3, 3220)}


def test_scope_change_requires_clarification():
    for question in ["只算 P003", "费用明细", "上个月的费用合计"]:
        assert lab.run(question, "费用合计") == {"action": "clarify"}


def test_followup_does_not_inherit_unrelated_task():
    assert lab.run("再算一次", "天气") == {"action": "clarify"}
