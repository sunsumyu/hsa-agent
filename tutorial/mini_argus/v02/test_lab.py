import os

import pytest

if os.environ.get("MINI_STARTER") == "v02":
    from . import starter as lab
else:
    from . import solution as lab


def test_tool():
    assert lab.agent("合计", lambda q: "total", lab.rows()) == (3, 3220)
    with pytest.raises(ValueError):
        lab.invoke("unknown", [])


def test_empty_result_is_valid_for_total():
    assert lab.invoke("total", []) == (0, 0)


@pytest.mark.parametrize("action", ["unknown", "9999"])
def test_unregistered_action_with_records(action):
    with pytest.raises(ValueError):
        lab.agent("今天会下雨吗", lambda question: action, lab.rows())


def test_decide_once_per_request():
    calls = []

    def decide(question):
        calls.append(question)
        return "total" if question == "费用合计" else "unknown"

    with pytest.raises(ValueError):
        lab.agent("今天会下雨吗", decide, lab.rows())
    assert lab.agent("费用合计", decide, lab.rows()) == (3, 3220)
    assert calls == ["今天会下雨吗", "费用合计"]
