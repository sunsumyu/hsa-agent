"""
tests/unit/test_episodic_failure_mode.py
========================================
验证情景记忆已按 A/B 实测结论收敛为纯离线失败治理模式（offline_only）：
- Consolidator 绝不向运行时记忆库/缓存写入失败样本；
- EpisodicMemory 仅召回并格式化 success=True 的成功经验，不再输出 <pitfall_warnings>；
- extract_consolidation_payload 仍保留 error_summary 供离线诊断。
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
async def test_consolidator_skips_failure_samples():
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
async def test_episodic_recall_and_format_ignore_failure_items():
    items = [
        MemoryItem(content={"question": "成功1", "methodology": "方法1", "success": True}, memory_type="episodic"),
        MemoryItem(content={"question": "失败1", "failure_reason": "避坑1", "success": False}, memory_type="episodic"),
        MemoryItem(content={"question": "成功2", "methodology": "方法2", "success": True}, memory_type="episodic"),
    ]
    episodic = EpisodicMemory(storage=_StubRelationalStorage(items))

    res = await episodic.recall_experience("测试", limit=3)
    assert [i.content["question"] for i in res] == ["成功1", "成功2"]

    prompt_text = episodic.format_experience_for_prompt(items)
    assert "【历史审计经验参考】" in prompt_text
    assert "方法1" in prompt_text
    assert "方法2" in prompt_text
    assert "<pitfall_warnings>" not in prompt_text
    assert "避坑1" not in prompt_text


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
