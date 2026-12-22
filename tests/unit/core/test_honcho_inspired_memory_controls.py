"""Offline unit tests for Honcho-inspired memory controls:
1. One-way observation echo-chamber guard in admission_guard.py (blocks agent self-writes to user profile).
2. Orthogonal two-layer refresh cadence & cold/warm signaling in layered_context.py.
"""

from __future__ import annotations

import pytest

from app.core.memory.admission_guard import validate_memory_admission
from app.core.memory.layered_context import (
    DEFAULT_SUPPLEMENT_CHAR_LIMIT,
    LayeredContextAssembler,
    LayeredContextConfig,
)


@pytest.mark.unit
@pytest.mark.parametrize("source", ["assistant", "ai", "agent", "reporter", "model_generated", "self_reflection"])
@pytest.mark.parametrize("category", ["user_preference", "feedback_rule"])
def test_admission_blocks_agent_self_observation_into_user_profile(source: str, category: str):
    ok, reason = validate_memory_admission(
        "用户偏好简明结论",
        memory_type="semantic",
        metadata={"category": category, "source": source},
    )
    assert ok is False
    assert reason == "AGENT_SELF_OBSERVATION_BLOCKED"


@pytest.mark.unit
def test_admission_allows_user_originated_profile_and_agent_non_profile_notes():
    ok_user, reason_user = validate_memory_admission(
        "用户偏好先给总额再列明细",
        memory_type="semantic",
        metadata={"category": "user_preference", "source": "user"},
    )
    assert ok_user is True
    assert reason_user is None

    ok_agent_conv, reason_conv = validate_memory_admission(
        "涉及医院统计需按机构编码去重",
        memory_type="semantic",
        metadata={"category": "audit_convention", "source": "assistant"},
    )
    assert ok_agent_conv is True
    assert reason_conv is None


@pytest.mark.unit
def test_layered_context_freezes_base_and_throttles_supplement():
    base_calls: list[bool] = []
    supp_calls = 0

    def _base(is_warm: bool) -> str:
        base_calls.append(is_warm)
        return f"BASE-{len(base_calls)}"

    def _supp() -> str:
        nonlocal supp_calls
        supp_calls += 1
        return f"SUPP-{supp_calls}"

    asm = LayeredContextAssembler(
        LayeredContextConfig(recall_mode="context", context_cadence=0, supplement_cadence=2)
    )

    txt1, flags1 = asm.assemble(session_id="s1", turn_index=1, base_provider=_base, supplement_provider=_supp)
    assert flags1 == {"base_refreshed": True, "supplement_refreshed": True}
    assert base_calls == [False]
    assert txt1 == "BASE-1\n\nSUPP-1"

    txt2, flags2 = asm.assemble(session_id="s1", turn_index=2, base_provider=_base, supplement_provider=_supp)
    assert flags2 == {"base_refreshed": False, "supplement_refreshed": False}
    assert txt2 == "BASE-1\n\nSUPP-1"

    txt3, flags3 = asm.assemble(session_id="s1", turn_index=3, base_provider=_base, supplement_provider=_supp)
    assert flags3 == {"base_refreshed": False, "supplement_refreshed": True}
    assert txt3 == "BASE-1\n\nSUPP-2"


@pytest.mark.unit
def test_layered_context_warm_base_refresh_and_truncation_and_tools_mode():
    warm_flags: list[bool] = []

    def _base(is_warm: bool) -> str:
        warm_flags.append(is_warm)
        return "B-WARM" if is_warm else "B-COLD"

    asm = LayeredContextAssembler(
        LayeredContextConfig(
            recall_mode="hybrid",
            context_cadence=2,
            supplement_cadence=1,
            supplement_char_limit=DEFAULT_SUPPLEMENT_CHAR_LIMIT,
        )
    )
    txt1, _ = asm.assemble(
        session_id="s2",
        turn_index=1,
        base_provider=_base,
        supplement_provider=lambda: "长" * (DEFAULT_SUPPLEMENT_CHAR_LIMIT + 100),
    )
    assert txt1.startswith("B-COLD\n\n")
    supp_part = txt1.split("\n\n", 1)[1]
    assert len(supp_part) == DEFAULT_SUPPLEMENT_CHAR_LIMIT
    assert supp_part.endswith("…")

    txt3, flags3 = asm.assemble(session_id="s2", turn_index=3, base_provider=_base)
    assert flags3["base_refreshed"] is True
    assert warm_flags == [False, True]
    assert txt3.startswith("B-WARM")

    # tools mode disables automatic injection entirely
    tools_asm = LayeredContextAssembler(LayeredContextConfig(recall_mode="tools"))
    t_txt, t_flags = tools_asm.assemble(
        session_id="s3",
        turn_index=1,
        base_provider=lambda _w: "SHOULD_NOT_APPEAR",
        supplement_provider=lambda: "NOPE",
    )
    assert t_txt == ""
    assert t_flags == {"base_refreshed": False, "supplement_refreshed": False}

    # invalidation clears state cleanly
    assert asm.invalidate("s2") is True
    assert asm.invalidate("s2") is False


@pytest.mark.unit
def test_memory_hub_get_layered_prompt_memory_reuses_frozen_base_and_throttles_supplement(monkeypatch):
    from app.core.memory.manager import MemoryHub

    hub = MemoryHub.__new__(MemoryHub)
    hub._prompt_snapshot_cache = {}
    base_calls = 0
    supp_calls = 0

    def _fake_frozen(session_id: str, user_id=None, tenant_id=None) -> str:
        nonlocal base_calls
        base_calls += 1
        return f"FROZEN_BASE_{base_calls}"

    def _fake_supp() -> str:
        nonlocal supp_calls
        supp_calls += 1
        return f"SESSION_SUPP_{supp_calls}"

    monkeypatch.setattr(hub, "get_frozen_prompt_memory", _fake_frozen)

    t1 = hub.get_layered_prompt_memory("sess-x", turn_index=1, supplement_provider=_fake_supp)
    t2 = hub.get_layered_prompt_memory("sess-x", turn_index=2, supplement_provider=_fake_supp)
    t3 = hub.get_layered_prompt_memory("sess-x", turn_index=3, supplement_provider=_fake_supp)

    assert t1 == "FROZEN_BASE_1\n\nSESSION_SUPP_1"
    assert t2 == "FROZEN_BASE_1\n\nSESSION_SUPP_1"
    assert t3 == "FROZEN_BASE_1\n\nSESSION_SUPP_2"
    assert base_calls == 1
    assert supp_calls == 2

    hub.invalidate_prompt_snapshot("sess-x")
    t4 = hub.get_layered_prompt_memory("sess-x", turn_index=4, supplement_provider=_fake_supp)
    assert t4 == "FROZEN_BASE_2\n\nSESSION_SUPP_3"


@pytest.mark.unit
def test_layered_context_total_budget_and_tool_visibility_matrix():
    assert LayeredContextConfig(recall_mode="hybrid").should_expose_memory_tools is True
    assert LayeredContextConfig(recall_mode="tools").should_expose_memory_tools is True
    assert LayeredContextConfig(recall_mode="context").should_expose_memory_tools is False

    asm = LayeredContextAssembler(
        LayeredContextConfig(recall_mode="hybrid", context_max_chars=12)
    )
    merged, _ = asm.assemble(
        session_id="s-cap",
        turn_index=1,
        base_provider=lambda _w: "BASE_123456",
        supplement_provider=lambda: "SUPP_999999",
    )
    assert len(merged) == 12
    assert merged.endswith("…")


@pytest.mark.unit
def test_memory_lifecycle_hooks_delegates_to_layered_when_turn_index_provided():
    from app.core.memory.provider_hooks import MemoryLifecycleHooks

    calls = []

    class _StubHub:
        def get_frozen_prompt_memory(self, **kwargs):
            calls.append(("frozen", kwargs))
            return "FROZEN"

        def get_layered_prompt_memory(self, **kwargs):
            calls.append(("layered", kwargs))
            return "LAYERED"

    hooks = MemoryLifecycleHooks(hub=_StubHub())
    assert hooks.inject_context("s1", user_id="u1") == "FROZEN"
    assert hooks.inject_context("s1", user_id="u1", turn_index=2) == "LAYERED"
    assert [c[0] for c in calls] == ["frozen", "layered"]
    assert calls[1][1]["turn_index"] == 2
