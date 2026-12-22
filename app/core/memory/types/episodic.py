"""
app/core/memory/types/episodic.py
=================================
[V178.5] 情景记忆层 (Episodic Memory Type) - 审计经验专家
"""

from typing import List, Any, Optional, Dict
from loguru import logger
from datetime import datetime
from app.core.memory.base import MemoryItem
from app.core.memory.storage.relational import RelationalStorage

class EpisodicMemory:
    """
    情景记忆：负责记录和召回过去的审计动作链、决策逻辑及执行结果。
    """
    def __init__(self, storage: RelationalStorage):
        self.storage = storage

    async def record_episode(self, question: str, action_chain: Dict[str, Any], importance: float = 0.5):
        """
        记录一次审计情景（Episode）
        """
        item = MemoryItem(
            content={"question": question, **action_chain},
            memory_type="episodic",
            importance=importance,
            metadata={"timestamp": datetime.now().isoformat(), "type": "audit_action"}
        )
        await self.storage.add([item])
        logger.info(f"💾 [EpisodicMemory] 已固化审计情景: {question[:20]}...")

    async def recall_experience(
        self,
        query: str,
        limit: int = 3,
        tenant_id: str = "default",
        storage: Optional[RelationalStorage] = None,
        failure_mode: Optional[str] = None,
    ) -> List[MemoryItem]:
        """
        召回历史审计经验。
        - offline_only: 仅返回 success=True 的成功经验（默认）。
        - recall_abstract_failure: 成功经验最多占 `limit` 条，额外追加最多 1 条抽象失败避坑提示，绝不挤占成功经验配额。
        """
        from app.core.config import settings

        mode = failure_mode or getattr(settings, "episodic_failure_mode", "offline_only")
        logger.debug(f"🔍 [EpisodicMemory] 正在回溯相关经验 (mode={mode}): {query[:30]}...")
        target_storage = storage or self.storage

        candidate_limit = max(limit * 3, 6)
        candidates = await target_storage.search(query, limit=candidate_limit, tenant_id=tenant_id)

        success_items = [
            item for item in candidates
            if isinstance(item.content, dict) and item.content.get("success", True) is True
        ][:limit]

        if mode != "recall_abstract_failure":
            return success_items

        failure_items = [
            item for item in candidates
            if isinstance(item.content, dict) and item.content.get("success", True) is False
        ][:1]
        return success_items + failure_items

    def format_experience_for_prompt(self, items: List[MemoryItem]) -> str:
        """
        将召回的情景格式化为 Agent 可用的经验提示词，并对成功经验与抽象避坑提示做区块隔离。
        """
        if not items:
            return "尚无类似审计经验参考。"

        success_items = [
            item for item in items
            if isinstance(item.content, dict) and item.content.get("success", True) is True
        ]
        failure_items = [
            item for item in items
            if isinstance(item.content, dict) and item.content.get("success", True) is False
        ]

        sections: List[str] = []
        if success_items:
            lines = ["【历史审计经验参考】"]
            for i, item in enumerate(success_items, 1):
                content = item.content
                q = content.get("question", "未知问题")
                method = content.get("methodology", "未知方法")
                tasks = [str(t).strip() for t in (content.get("tasks") or []) if str(t).strip()][:4]
                task_line = f"\n   拆解步骤: {'；'.join(tasks)}" if tasks else ""
                lines.append(f"{i}. 问题: {q}\n   结果: 成功\n   经验建议: {method}{task_line}")
            sections.append("\n".join(lines))

        if failure_items:
            warn_lines = ["<pitfall_warnings>"]
            for i, item in enumerate(failure_items, 1):
                content = item.content
                q = content.get("question", "未知问题")
                reason = content.get("failure_reason") or content.get("methodology") or "历史执行未闭环"
                warn_lines.append(f"{i}. 相似问题: {q}\n   避坑提示: {reason}")
            warn_lines.append("</pitfall_warnings>")
            sections.append("\n".join(warn_lines))

        return "\n\n".join(sections) if sections else "尚无类似审计经验参考。"
