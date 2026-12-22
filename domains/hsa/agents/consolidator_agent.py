"""
app/consolidator_agent.py
=========================
[V150.0] 审计固化智能体 (Consolidator Agent)

负责：
1. 经验固化：将执行成功的审计路径（Task + SQL）保存至 FAISS 经验库。
2. 精准缓存：将用户原始问题与验证通过的 SQL 绑定，实现秒级二次命中。
"""

from dataclasses import dataclass
from typing import Dict, Any, List, Optional
from loguru import logger
from app.core.memory.consolidation_guard import validate_sql_for_consolidation
from app.core.memory.experience import experience_manager
from app.core.memory.semantic_memory import action_cache_manager
from app.core.registry.schema_registry import schema_registry

@dataclass(frozen=True)
class ConsolidationPayload:
    """[Matt Pocock 契约] 经验固化所需的强类型最小输入切片 (Input Slice)"""
    user_input: str
    tasks: List[str]
    sql: str
    sql_history: List[str]
    methodology: str
    is_successful: bool
    audit_timestamp: Optional[str] = None
    execution_tier: Optional[str] = None
    error_summary: str = ""

def extract_consolidation_payload(state: Dict[str, Any]) -> ConsolidationPayload:
    """[纯函数提取器] 从图状态字典中提取经验固化最小强类型切片，并判定路径是否成功闭环。

    判定 `is_successful` 需同时满足：存在拆解任务与 SQL、无 `error_log`、存在非失败的 `raw_data`、
    且 `sql_validated` 不为 False。
    """
    tasks = state.get("tasks") or []
    sql = state.get("sql_query") or ""
    sql_history = state.get("sql_history") or []
    methodology = state.get("methodology") or ""
    
    metadata = state.get("metadata") or {}
    user_input = state.get("current_turn_query") or metadata.get("user_question") or ""
    
    if not user_input:
        from langchain_core.messages import HumanMessage
        for msg in reversed(state.get("messages") or []):
            if isinstance(msg, (HumanMessage, tuple)) or (hasattr(msg, "type") and msg.type in ("human", "user")):
                user_input = msg[1] if isinstance(msg, tuple) else str(msg.content)
                break

    has_error = bool(state.get("error_log"))
    sql_validated = state.get("sql_validated")
    raw_data = str(state.get("raw_data") or "")
    has_data = bool(raw_data.strip()) and "查询失败" not in raw_data
    has_valid_tasks = bool(tasks) and bool(sql or sql_history)

    is_successful = has_valid_tasks and (not has_error) and has_data and (sql_validated is not False)

    error_summary = ""
    if not is_successful:
        raw_err = str(state.get("error_log") or "").strip()
        if not raw_err and "查询失败" in raw_data:
            raw_err = raw_data.strip()
        if not raw_err and sql_validated is False:
            raw_err = "SQL 未通过静态安全或逻辑校验"
        error_summary = raw_err[:240]

    return ConsolidationPayload(
        user_input=user_input,
        tasks=list(tasks),
        sql=sql,
        sql_history=list(sql_history),
        methodology=methodology,
        is_successful=is_successful,
        audit_timestamp=metadata.get("audit_timestamp"),
        execution_tier=metadata.get("execution_tier"),
        error_summary=error_summary,
    )

class AuditConsolidatorAgent:
    """审计经验固化智能体：负责在物理取证闭环后，安全沉淀可复用 SQL 范例与长期情景记忆。"""

    def __init__(self):
        """初始化固化智能体（无内部可变状态）。"""
        pass

    async def consolidate(self, state: Dict[str, Any]) -> Dict[str, Any]:
        """从图状态提取切片并执行多级经验固化。"""
        payload = extract_consolidation_payload(state)
        return await self.persist_payload(payload)

    async def persist_payload(self, payload: ConsolidationPayload) -> Dict[str, Any]:
        """对通过有效性校验的审计成果切片执行双层安全固化。

        核心防线：
        1. 若 `is_successful` 为 False 则立即跳过，防止失败样本污染知识库；
        2. 语义/缓存层：L2 多专家或多 SQL 任务跳过单条 ActionCache（防局部 SQL 覆盖全维语义）；
           单 SQL 任务必须通过 `validate_sql_for_consolidation` 经验防投毒门禁后，
           方能写入 `experience_manager` 与绑定 `schema_hash` 指纹的 `action_cache_manager`；
        3. 长期记忆层：异步写入 `memory_hub.episodic` 情景记忆库。
        """
        if not payload.is_successful:
            from app.core.config import settings

            failure_mode = getattr(settings, "episodic_failure_mode", "offline_only")
            if failure_mode != "recall_abstract_failure":
                logger.warning("🚫 [Consolidator] 审计逻辑未闭环或无数据，跳过经验沉淀")
                return {}

            if payload.user_input and payload.error_summary:
                await self._persist_abstract_failure(payload)
            return {}

        logger.info(f"✨ [Consolidator] 正在为问题「{payload.user_input[:15]}...」执行经验沉淀...")

        # 1. 语义/缓存层 (L2 多维协同或多 SQL 任务跳过单条 ActionCache 缓存，防局部 SQL 覆盖全维度语义)
        is_multi_sql_l2 = payload.execution_tier == "L2_MULTI_AGENT" or len(payload.sql_history) > 1
        if not is_multi_sql_l2:
            sql_ok, guard_reason = validate_sql_for_consolidation(payload.sql)
            if not sql_ok:
                logger.warning(f"🚨 [Consolidator] SQL 未通过固化复用门禁 ({guard_reason})，跳过经验库与动作缓存")
            else:
                try:
                    experience_manager.save_audit_experience(payload.tasks, payload.sql)
                    if payload.user_input:
                        current_fingerprint = {
                            "prompt_version": "2.0",
                            "schema_hash": schema_registry.get_schema_hash(),
                        }
                        action_cache_manager.save(
                            payload.user_input,
                            payload.sql,
                            tasks=payload.tasks,
                            methodology=payload.methodology,
                            fingerprint=current_fingerprint,
                        )
                except Exception as e:
                    logger.warning(f"兼容层保存失败: {e}")

        # 2. 企业级分层记忆层 (V3 Episodic Memory)
        try:
            from app.core.memory.manager import memory_hub
            episode_data = {
                "tasks": payload.tasks,
                "sql": payload.sql,
                "sql_history": payload.sql_history,
                "methodology": payload.methodology,
                "success": True,
                "timestamp": payload.audit_timestamp
            }
            await memory_hub.episodic.record_episode(payload.user_input, episode_data, importance=0.8)
            logger.success("✅ [Consolidator] 审计经验已成功沉淀至 Episodic Memory 层")
        except Exception as e:
            logger.warning(f"Episodic 记忆沉淀失败: {e}")

        return {}

    async def _persist_abstract_failure(self, payload: ConsolidationPayload) -> None:
        """在开启 recall_abstract_failure 时，仅向 EpisodicMemory 写入剥离 SQL 后的抽象避坑提示。"""
        import re

        reason = re.sub(
            r"\b(SELECT|WITH|FROM|WHERE|JOIN)\b[\s\S]*",
            "[已脱敏SQL片段]",
            payload.error_summary,
            flags=re.IGNORECASE,
        ).strip()
        if not reason:
            return
        try:
            from app.core.memory.manager import memory_hub

            episode_data = {
                "tasks": payload.tasks[:3],
                "failure_reason": reason[:200],
                "success": False,
                "timestamp": payload.audit_timestamp,
            }
            await memory_hub.episodic.record_episode(payload.user_input, episode_data, importance=0.4)
            logger.info("📝 [Consolidator] 已记录抽象失败避坑提示至 EpisodicMemory（已剥离 SQL）")
        except Exception as e:
            logger.warning(f"抽象失败情景写入失败: {e}")

# 单例导出
consolidator_agent = AuditConsolidatorAgent()
