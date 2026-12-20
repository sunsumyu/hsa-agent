import os

if os.environ.get("MINI_STARTER") == "v03":
    from . import starter as lab
else:
    from . import solution as lab


def test_routing():
    graph = lab.workflow()
    assert graph.invoke({"action": "total"})["result"] == (3, 3220)
    assert "result" not in graph.invoke({"action": "clarify"})


def test_previous_result_does_not_leak_into_clarification():
    graph = lab.workflow()
    last = graph.invoke({"action": "total"})
    assert graph.invoke({**last, "action": "clarify"}) == {"action": "clarify"}


def test_no_execution_for_unrecognized_actions():
    graph = lab.workflow()
    for action in ("clarify", "unknown"):
        assert list(graph.stream({"action": action}, stream_mode="updates")) == []
