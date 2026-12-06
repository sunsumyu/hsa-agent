"""Unit tests for ActionLoopDetector and ToolEngine loop early-stop."""

import pytest

from app.core.tool_engine.engine import ToolEngine
from app.core.tool_engine.loop_detector import ActionLoopDetector, action_loop_scope


@pytest.mark.unit
def test_action_loop_detector_catches_exact_repeat_and_oscillation():
    det = ActionLoopDetector(window_size=8, repeat_threshold=3)
    assert det.record_and_check("execute_audit_sql", {"sql": "SELECT 1"}) is None
    assert det.record_and_check("execute_audit_sql", {"sql": "SELECT 1"}) is None
    assert det.record_and_check("execute_audit_sql", {"sql": "SELECT 1"}) == "EXACT_REPEAT:execute_audit_sql"

    osc = ActionLoopDetector(window_size=8, repeat_threshold=5)
    assert osc.record_and_check("tool_a", {"x": 1}) is None
    assert osc.record_and_check("tool_b", {"y": 2}) is None
    assert osc.record_and_check("tool_a", {"x": 1}) is None
    assert osc.record_and_check("tool_b", {"y": 2}) == "OSCILLATION_LOOP:tool_a<->tool_b"


@pytest.mark.unit
@pytest.mark.asyncio
async def test_tool_engine_aborts_on_active_action_loop():
    engine = ToolEngine()
    call = {"id": "c1", "name": "submit_audit_plan", "args": {"tasks": ["t1"], "methodology": "m1"}}
    with action_loop_scope(repeat_threshold=2):
        first = await engine.execute(call)
        assert first.is_success is True
        second = await engine.execute(call)
        assert second.is_success is False
        assert second.error_type == "ACTION_LOOP_DETECTED"
