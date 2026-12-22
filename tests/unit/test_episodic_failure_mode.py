"""
tests/unit/test_episodic_failure_mode.py
========================================
验证情景记忆失败经验策略开关 (`episodic_failure_mode`) 的写入隔离、脱敏与召回配额隔离。
"""

import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from app.core.memory.base import MemoryItem
from app.core.memory.types.episodic import EpisodicMemory
from domains.hsa.agents.consolidator_agent import (
    AuditConsolidatorAgent,
    ConsolidationPayload,
    extract_consolidation_payload,
)


class _StubRelationalStorage:
    def __init__(self, items=None):
        self.items = list(items or [])

    async def add(self, items):
        self.items.extend(items)

    async def search(self, query: str, limit: int = 10, tenant_id: str = "default"):
        return self.items[:limit]


@pytest.mark.unit
@pytest.mark.asyncio
async def test_consolidator_skips_failure_in_offline_only_mode():
    agent = AuditConsolidatorAgent()
    payload = ConsolidationPayload(
        user_input="按医院汇总重复收费金额",
        tasks=["汇总明细"],
        sql="SELECT * FROM bad_table",
        sql_history=["SELECT * FROM bad_table"],
        methodology="",
        is_successful=False,
        error_summary="Unknown column bad_col in SELECT * FROM bad_table",
    )

    mock_episodic = MagicMock()
    mock_episodic.record_episode = AsyncMock()
    mock_hub = MagicMock(episodic=mock_episodic)

    with (
        patch("app.core.config.settings.episodic_failure_mode", "offline_only"),
        patch("app.core.memory.manager.memory_hub", mock_hub),
        patch("domains.hsa.agents.consolidator_agent.action_cache_manager") as mock_cache,
        patch("domains.hsa.agents.consolidator_agent.experience_manager") as mock_exp,
    ):
        await agent.persist_payload(payload)

    mock_episodic.record_episode.assert_not_awaited()
    mock_cache.save.assert_not_called()
    mock_exp.save_audit_experience.assert_not_called()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_consolidator_records_sanitized_abstract_failure_without_touching_cache():
    agent = AuditConsolidatorAgent()
    payload = ConsolidationPayload(
        user_input="按医院汇总重复收费金额",
        tasks=["汇总明细"],
        sql="SELECT secret_col FROM wrong_table",
        sql_history=["SELECT secret_col FROM wrong_table"],
        methodology="",
        is_successful=False,
        error_summary="主客体关联方向错误 SELECT secret_col FROM wrong_table WHERE 1=1",
    )

    mock_episodic = MagicMock()
    mock_episodic.record_episode = AsyncMock()
    mock_hub = MagicMock(episodic=mock_episodic)

    with (
        patch("app.core.config.settings.episodic_failure_mode", "recall_abstract_failure"),
        patch("app.core.memory.manager.memory_hub", mock_hub),
        patch("domains.hsa.agents.consolidator_agent.action_cache_manager") as mock_cache,
        patch("domains.hsa.agents.consolidator_agent.experience_manager") as mock_exp,
    ):
        await agent.persist_payload(payload)

    mock_cache.save.assert_not_called()
    mock_exp.save_audit_experience.assert_not_called()
    mock_episodic.record_episode.assert_awaited_once()

    _, episode_data = mock_episodic.record_episode.await_args.args
    assert episode_data["success"] is False
    assert "sql" not in episode_data
    assert "sql_history" not in episode_data
    assert "secret_col" not in episode_data["failure_reason"]
    assert "主客体关联方向错误" in episode_data["failure_reason"]


@pytest.mark.unit
@pytest.mark.asyncio
async def test_episodic_recall_isolates_failure_quota_and_respects_mode():
    items = [
        MemoryItem(content={"question": "成功1", "methodology": "方法1", "success": True}, memory_type="episodic"),
        MemoryItem(content={"question": "失败1", "failure_reason": "避坑1", "success": False}, memory_type="episodic"),
        MemoryItem(content={"question": "失败2", "failure_reason": "避坑2", "success": False}, memory_type="episodic"),
        MemoryItem(content={"question": "成功2", "methodology": "方法2", "success": True}, memory_type="episodic"),
    ]
    episodic = EpisodicMemory(storage=_StubRelationalStorage(items))

    offline_res = await episodic.recall_experience("测试", limit=2, failure_mode="offline_only")
    assert [i.content["question"] for i in offline_res] == ["成功1", "成功2"]

    ab_res = await episodic.recall_experience("测试", limit=2, failure_mode="recall_abstract_failure")
    assert [i.content["question"] for i in ab_res] == ["成功1", "成功2", "失败1"]

    prompt_text = episodic.format_experience_for_prompt(ab_res)
    assert "【历史审计经验参考】" in prompt_text
    assert "<pitfall_warnings>" in prompt_text
    assert "避坑1" in prompt_text
    assert "避坑2" not in prompt_text


@pytest.mark.unit
def test_extract_consolidation_payload_captures_error_summary_on_failure():
    payload = extract_consolidation_payload(
        {
            "current_turn_query": "统计重复住院",
            "tasks": ["查明细"],
            "sql_query": "SELECT 1",
            "raw_data": "查询失败: 超时",
            "error_log": "ClickHouse 语法错误",
        }
    )
    assert payload.is_successful is False
    assert "ClickHouse 语法错误" in payload.error_summary
