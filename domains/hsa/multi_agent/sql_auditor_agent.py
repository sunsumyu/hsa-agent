"""
app/multi_agent/sql_auditor_agent.py
====================================
L2 异构专员之二：上下文物理隔离的并发数仓核算专员池（SQLAuditorSubagent）。

核心职责：
1. 状态物理隔离：为每个 `SubTaskSpec` 构造独立的子会话状态栈（`_build_isolated_state`），互不串扰；
2. 跨模态线索注入：自动把 `GraphClueArtifact` 的 ClickHouse 侧载临时表 JOIN 契约（或离线兜底子查询）
   以及 `PolicyReviewer` 的打回重算 `exclusion_criteria` 注入子任务指令；
3. 并发扇出与确定性对账：通过 `asyncio.gather` 并发执行并经 `AuditMetricEvaluator` 核算笔数与金额。
"""

from __future__ import annotations

import asyncio
from typing import Any, Callable, Dict, List, Optional

from langchain_core.messages import HumanMessage
from loguru import logger

from domains.hsa.multi_agent.contracts import GraphClueArtifact, RevisionDirective, SQLAuditArtifact, SubTaskSpec
from domains.hsa.reporting.audit_metric_evaluator import AuditMetricEvaluator
from domains.hsa.reporting.report_renderer import report_renderer


def _enrich_instruction_with_graph_clue(
    instruction: str,
    graph_clue: Optional[GraphClueArtifact],
) -> str:
    """将图谱侦查结果注入 SQL 子任务指令：在线侧载时拼接临时表 INNER JOIN 契约，离线时切换共享手机号子查询。"""
    if not graph_clue:
        return instruction
    if graph_clue.succeeded and graph_clue.temp_table:
        return (
            f"{instruction}\n【图谱侧载契约】：图谱侦查专员已将嫌疑参保人 psn_no 侧载至 ClickHouse 内存临时表 "
            f"`{graph_clue.temp_table}` (含单列 `id`)。请直接对 `fqz_gz_jzsj_all_ql` 与 `{graph_clue.temp_table}` "
            f"执行 `INNER JOIN {graph_clue.temp_table} ON fqz_gz_jzsj_all_ql.psn_no = {graph_clue.temp_table}.id` 核算金额与记录！"
        )
    if graph_clue.degraded_to_relational:
        return (
            f"{instruction}\n【关系库兜底指引】：图数据库当前离线，请在 `fqz_gz_jzsj_all_ql` 中使用子查询定位共享手机号："
            "`WHERE tel != '' AND tel IN (SELECT tel FROM fqz_gz_jzsj_all_ql WHERE tel != '' GROUP BY tel HAVING uniqExact(psn_no) > 1)` 统计涉案记录与金额！"
        )
    return instruction


def _enrich_instruction_with_revision(
    instruction: str,
    directive: Optional[RevisionDirective],
) -> str:
    """将 PolicyReviewer 下发的复核打回剔除条件（exclusion_criteria）追加到 SQL 指令中。"""
    if not directive or not directive.exclusion_criteria.strip():
        return instruction
    return (
        f"{instruction}\n【复核打回重算指令】：请严格按以下条件在 SQL WHERE 中补充筛选/剔除并重新核算笔数与金额："
        f"{directive.exclusion_criteria.strip()}"
    )


def _build_isolated_state(
    subtask: SubTaskSpec,
    session_id: str,
    scoped_query: str,
    graph_clue: Optional[GraphClueArtifact],
    round_index: int = 0,
) -> Dict[str, Any]:
    """为单个子任务构造物理隔离的状态字典（派生独立子 session_id，避免多并发子任务共享历史消息）。"""
    scoped_session = f"{session_id}:{subtask.subtask_id}" if round_index <= 0 else f"{session_id}:{subtask.subtask_id}:r{round_index}"
    return {
        "session_id": scoped_session,
        "current_turn_query": scoped_query,
        "tasks": [subtask.focus_title],
        "methodology": f"专项独立取证：{subtask.focus_title}",
        "messages": [HumanMessage(content=scoped_query)],
        "metadata": {"user_question": scoped_query},
        "temp_table": graph_clue.temp_table if (graph_clue and graph_clue.succeeded) else None,
        "retry_count": 0,
        "sql_history": [],
    }


class SQLAuditorSubagent:
    """上下文物理隔离的数仓核算专员池：每个子任务独享临时状态栈，支持并发扇出。"""

    def __init__(
        self,
        coder_executor: Optional[Callable[..., Any]] = None,
        subtask_timeout_s: float = 90.0,
    ):
        """初始化数仓专员池，支持注入自定义 coder 执行函数与单子任务超时上限。"""
        self._coder_executor = coder_executor
        self._subtask_timeout_s = subtask_timeout_s

    async def _invoke_coder(self, isolated_state: Dict[str, Any], config: Any) -> Dict[str, Any]:
        """在隔离状态下调用 Coder 执行单维度取证。"""
        if self._coder_executor is not None:
            return await self._coder_executor(isolated_state, config)
        from domains.hsa.agents.coder_agent import coder_agent

        return await coder_agent.execute(isolated_state, config or {})

    async def run_subtask(
        self,
        subtask: SubTaskSpec,
        session_id: str,
        config: Any = None,
        graph_clue: Optional[GraphClueArtifact] = None,
        revision_directive: Optional[RevisionDirective] = None,
        round_index: int = 0,
    ) -> SQLAuditArtifact:
        """执行单个隔离数仓核查子任务，并用 `AuditMetricEvaluator` 确定性核算行计数与总金额。"""
        scoped_query = _enrich_instruction_with_graph_clue(subtask.query_instruction, graph_clue)
        scoped_query = _enrich_instruction_with_revision(scoped_query, revision_directive)
        isolated_state = _build_isolated_state(subtask, session_id, scoped_query, graph_clue, round_index=round_index)

        try:
            coro = self._invoke_coder(isolated_state, config)
            if self._subtask_timeout_s and self._subtask_timeout_s > 0:
                res = await asyncio.wait_for(coro, timeout=self._subtask_timeout_s)
            else:
                res = await coro
            res_dict = res or {}
            raw_str = str(res_dict.get("raw_data") or "")
            parsed_rows = report_renderer.clean_and_parse_raw_data(raw_str)
            hard_count, hard_sum = AuditMetricEvaluator.extract_totals(parsed_rows)
        except (asyncio.TimeoutError, TimeoutError):
            logger.warning(
                f"⏱️ [SQLAuditor] 子任务 {subtask.subtask_id} 执行超时 (>{self._subtask_timeout_s:.0f}s)"
            )
            return SQLAuditArtifact(
                subtask_id=subtask.subtask_id,
                focus_title=subtask.focus_title,
                validated=False,
                error=f"子任务执行超时 (>{self._subtask_timeout_s:.0f}s)",
            )
        except Exception as exc:
            logger.warning(f"[SQLAuditor] 子任务 {subtask.subtask_id} 执行异常: {exc}")
            return SQLAuditArtifact(
                subtask_id=subtask.subtask_id,
                focus_title=subtask.focus_title,
                validated=False,
                error=str(exc),
            )

        is_infra = bool((res_dict.get("metadata") or {}).get("infra_error"))
        return SQLAuditArtifact(
            subtask_id=subtask.subtask_id,
            focus_title=subtask.focus_title,
            sql_query=str(res_dict.get("sql_query") or ""),
            raw_data=raw_str,
            row_count=hard_count,
            total_amount=hard_sum,
            validated=bool(res_dict.get("sql_validated", False)),
            infra_error=is_infra,
            error=res_dict.get("error_log"),
            retrieved_citations=list(res_dict.get("retrieved_citations") or []),
        )

    async def run_parallel(
        self,
        subtasks: List[SubTaskSpec],
        session_id: str,
        config: Any = None,
        graph_clue: Optional[GraphClueArtifact] = None,
        revision_directive: Optional[RevisionDirective] = None,
        round_index: int = 0,
    ) -> List[SQLAuditArtifact]:
        """并发扇出执行全部子任务，返回与输入顺序一致的 `SQLAuditArtifact` 列表。"""
        coros = [
            self.run_subtask(
                st,
                session_id=session_id,
                config=config,
                graph_clue=graph_clue,
                revision_directive=revision_directive,
                round_index=round_index,
            )
            for st in subtasks
        ]
        raw_results = await asyncio.gather(*coros, return_exceptions=True)
        artifacts: List[SQLAuditArtifact] = []
        for st, item in zip(subtasks, raw_results):
            if isinstance(item, asyncio.CancelledError):
                raise item
            if isinstance(item, BaseException):
                logger.warning(f"[SQLAuditor] 并发子任务 {st.subtask_id} 捕获未预期异常: {item}")
                artifacts.append(
                    SQLAuditArtifact(
                        subtask_id=st.subtask_id,
                        focus_title=st.focus_title,
                        validated=False,
                        error=str(item),
                    )
                )
            else:
                artifacts.append(item)
        return artifacts
