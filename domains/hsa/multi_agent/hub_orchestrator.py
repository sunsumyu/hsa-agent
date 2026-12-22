"""
app/multi_agent/hub_orchestrator.py
===================================
L2 异构多专家协同中枢（Multi-Agent Hub Orchestrator）。

协同流水线（均在 `CompensationScope` 事务保护下运行）：
1. 图谱侦查（可选 `GraphDetectiveSubagent`）：隔离关系表 Schema 专攻 Cypher，将嫌疑 ID 侧载为 ClickHouse 临时表；
   若 Neo4j 离线则显式降级为关系库子查询，并记录 `DegradedStepRecord` 供报告披露；
2. 并发数仓核算（`SQLAuditorSubagent.run_parallel`）：各维度子任务独享独立状态栈并发执行 SQL 与确定性核算；
3. 盲审与打回重算闭环（可选 `PolicyReviewerSubagent`）：隐去前序 SQL 推导，对初筛结果做临床豁免与法规复核；
   若裁决为 `REVISE` 且未超 `max_review_rounds`，携带 `exclusion_criteria` 定向重跑目标子任务；
4. 退出 `CompensationScope` 时自动 LIFO 回收临时表并汇总明细、方法论与去重引文台账。
"""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional, Tuple

from langchain_core.messages import AIMessage

from app.api.stream_protocol_renderer import emit_progress_status
from app.core.rag.citation_ledger import merge_citation_ledgers
from app.core.sql_evidence_resolver import resolve_user_query
from app.core.tool_engine.transaction_guard import (
    CompensationScope,
    DegradedStepRecord,
    ToolEffectLevel,
    ToolErrorPolicy,
    ToolExecutionSpec,
)
from domains.hsa.multi_agent.contracts import (
    GraphClueArtifact,
    OrchestrationPlan,
    ReviewVerdictArtifact,
    RevisionDirective,
    SQLAuditArtifact,
    SubTaskSpec,
)
from domains.hsa.multi_agent.graph_detective_agent import GraphDetectiveSubagent
from domains.hsa.multi_agent.policy_reviewer_agent import PolicyReviewerSubagent
from domains.hsa.multi_agent.sql_auditor_agent import SQLAuditorSubagent
from domains.hsa.multi_agent.tier_classifier import classify_execution_plan
from domains.hsa.reporting.report_renderer import report_renderer

_GRAPH_SPEC = ToolExecutionSpec(
    tool_name="graph_detective",
    effect_level=ToolEffectLevel.EPHEMERAL_STATE,
    error_policy=ToolErrorPolicy.DEGRADE_WITH_DISCLOSURE,
    disclosure_label="图谱关联联查降级，本次核查结论仅基于主数仓明细",
)


def _merge_sql_artifacts(artifacts: List[SQLAuditArtifact]) -> Dict[str, Any]:
    """合并并发 SQL 专员产出的多维明细行，注入 `_audit_dimension` 维度标签并聚合校验状态。"""
    combined_rows: List[Dict[str, Any]] = []
    sql_list: List[str] = []
    for art in artifacts:
        if art.sql_query:
            sql_list.append(art.sql_query)
        for row in report_renderer.clean_and_parse_raw_data(art.raw_data):
            enriched = dict(row)
            enriched.setdefault("_audit_dimension", art.focus_title)
            combined_rows.append(enriched)
    from domains.hsa.reporting.row_totals_extractor import extract_structured_totals

    last_sql = sql_list[-1] if sql_list else ""
    return {
        "raw_data": json.dumps(combined_rows, ensure_ascii=False),
        "evidence_row_count": len(combined_rows),
        "structured_totals": extract_structured_totals(combined_rows, sql=last_sql) if combined_rows else None,
        "sql_query": last_sql,
        "sql_history": sql_list,
        "sql_validated": any(a.validated for a in artifacts),
    }


def _build_hub_summary_and_methodology(
    sql_artifacts: List[SQLAuditArtifact],
    verdict: Optional[ReviewVerdictArtifact],
    plan: OrchestrationPlan,
    revision_notes: Optional[List[str]] = None,
    degraded_steps: Optional[List[DegradedStepRecord]] = None,
) -> Tuple[str, str]:
    """基于各维度确定性汇总笔数/金额、复核重算记录、降级披露与政策意见生成中文摘要与方法论。"""
    total_amt = sum(a.total_amount for a in sql_artifacts)
    total_cnt = sum(a.row_count for a in sql_artifacts)
    dim_lines = [f"- **{a.focus_title}**：检出 {a.row_count} 笔，金额 ¥{a.total_amount:,.2f}" for a in sql_artifacts]
    revision_block = ""
    if revision_notes:
        rev_lines = "\n".join(f"- {note}" for note in revision_notes)
        revision_block = f"\n\n### 复核打回重算记录\n{rev_lines}"
    degradation_block = ""
    if degraded_steps:
        deg_lines = "\n".join(f"- {step.disclosure}（原因：{step.reason}）" for step in degraded_steps)
        degradation_block = f"\n\n### 降级与风险披露\n{deg_lines}"
    review_block = f"\n\n### 临床与法规独立复核意见\n{verdict.adjusted_summary}" if verdict else ""
    summary_md = (
        f"## 异构多专家联合核查结果\n"
        f"本次协同取证共覆盖 {len(sql_artifacts)} 个专项维度，合计锁定记录 {total_cnt} 笔，涉案金额 ¥{total_amt:,.2f}：\n"
        + "\n".join(dim_lines)
        + revision_block
        + degradation_block
        + review_block
    )
    methodology = f"L2 多专家协同（{plan.reason}）"
    if verdict and verdict.statutory_citations:
        methodology += f" | 法规依据：{'; '.join(verdict.statutory_citations)}"
    return summary_md, methodology


def _collect_hub_citations(
    sql_artifacts: List[SQLAuditArtifact],
    verdict: Optional[ReviewVerdictArtifact],
) -> List[Dict[str, Any]]:
    """汇总 L2 数仓专员与政策复核专员检索到的去重引文台账。"""
    combined: List[Dict[str, Any]] = []
    for art in sql_artifacts:
        if art.retrieved_citations:
            combined = merge_citation_ledgers(combined, art.retrieved_citations)
    if verdict and verdict.citations_ledger:
        combined = merge_citation_ledgers(combined, verdict.citations_ledger)
    return combined


def _cleanup_sideload_temp_table(temp_table: Optional[str]) -> None:
    """CompensationScope 退出回调：删除 Neo4j 侧载到 ClickHouse 的临时表释放内存资源。"""
    if not temp_table:
        return
    from domains.hsa.skills.federated.federated_sideload_buffer import federated_sideload_buffer

    federated_sideload_buffer.drop_temp_table(temp_table)


def _should_trigger_revision(
    verdict: Optional[ReviewVerdictArtifact],
    round_idx: int,
    max_rounds: int,
) -> bool:
    """判定是否触发打回重算：需同时满足未达轮次上限、裁决为 REVISE 且含可执行剔除条件。"""
    return bool(
        round_idx < max_rounds
        and verdict is not None
        and verdict.verdict == "REVISE"
        and verdict.revision_directive is not None
        and verdict.revision_directive.exclusion_criteria.strip()
    )


def _merge_revised_artifacts(
    original: List[SQLAuditArtifact],
    revised: List[SQLAuditArtifact],
) -> List[SQLAuditArtifact]:
    """用校验通过的重算结果按 `subtask_id` 原位替换旧交付物，失败项保留原值防止结果回退丢失。"""
    valid_map = {art.subtask_id: art for art in revised if art.validated}
    return [valid_map.get(orig.subtask_id, orig) for orig in original]


def _select_revision_subtasks(
    plan: OrchestrationPlan,
    directive: RevisionDirective,
) -> List[SubTaskSpec]:
    """根据 `RevisionDirective.target_subtask_ids` 筛选需重算的子任务，为空时全量重算。"""
    if not directive.target_subtask_ids:
        return plan.subtasks
    selected = [st for st in plan.subtasks if st.subtask_id in directive.target_subtask_ids]
    return selected or plan.subtasks


def _build_l2_infra_circuit_break_patch(
    sql_artifacts: List[SQLAuditArtifact],
    metadata: Dict[str, Any],
    trace: List[str],
) -> Dict[str, Any]:
    """L2 多专家协同遇底层数据引擎不可达时的脱敏熔断补丁。"""
    safe_msg = next(
        (a.error for a in sql_artifacts if a.infra_error and a.error),
        "当前智能稽核服务暂时不可用，请稍后重试；如持续异常，请联系系统管理员。",
    )
    trace.append("L2_INFRA_CIRCUIT_BREAK")
    return {
        "raw_data": "",
        "evidence_row_count": 0,
        "sql_query": "",
        "sql_history": [],
        "sql_validated": False,
        "error_log": safe_msg,
        "messages": [AIMessage(content=safe_msg)],
        "execution_trace": trace,
        "metadata": {
            **metadata,
            "infra_error": True,
            "synthesis_done": True,
            "direct_response": safe_msg,
        },
    }


class MultiAgentHubOrchestrator:
    """L2 异构多专家协同中枢：按计划串联图谱侦查、并发数仓核算与独立法规质证。"""

    def __init__(
        self,
        graph_agent: Optional[GraphDetectiveSubagent] = None,
        sql_agent: Optional[SQLAuditorSubagent] = None,
        policy_agent: Optional[PolicyReviewerSubagent] = None,
    ):
        """支持依赖注入三大异构专员（测试时可传入 Mock 子智能体）。"""
        self._graph = graph_agent or GraphDetectiveSubagent()
        self._sql = sql_agent or SQLAuditorSubagent()
        self._policy = policy_agent or PolicyReviewerSubagent()

    async def _run_graph_guarded(
        self,
        scope: CompensationScope,
        user_q: str,
        config: Any,
        trace: List[str],
    ) -> GraphClueArtifact:
        """在 CompensationScope 保护下执行图谱侦查，注册临时表回收补偿并在失败时非静默降级。"""
        fallback = GraphClueArtifact(
            succeeded=False,
            degraded_to_relational=True,
            summary="图谱关联查询异常，已降级为主数仓核算",
        )
        clue = await scope.execute_guarded(
            _GRAPH_SPEC,
            lambda: self._graph.investigate(user_q, config=config),
            compensate_fn=lambda c: _cleanup_sideload_temp_table(c.temp_table)
            if c and c.succeeded and c.temp_table
            else None,
            fallback_value=fallback,
        )
        if not clue.succeeded and not any(d.tool_name == _GRAPH_SPEC.tool_name for d in scope.degraded_steps):
            scope.record_degradation(
                _GRAPH_SPEC.tool_name,
                clue.summary or "图谱查询未命中或降级",
                disclosure=_GRAPH_SPEC.disclosure_label,
            )
        trace.append(f"GRAPH_DETECTIVE:succeeded={clue.succeeded},temp={clue.temp_table}")
        return clue

    async def _run_review_and_revision_loop(
        self,
        *,
        user_q: str,
        plan: OrchestrationPlan,
        sql_artifacts: List[SQLAuditArtifact],
        session_id: str,
        config: Any,
        graph_clue: Optional[GraphClueArtifact],
        trace: List[str],
        scope: Optional[CompensationScope] = None,
    ) -> Tuple[List[SQLAuditArtifact], ReviewVerdictArtifact, List[str]]:
        """执行「政策盲审 -> 打回重算 -> 终审锁定」有界反馈闭环，记录重算前后笔数与金额变化。"""
        rev_round = 0
        revision_notes: List[str] = []
        verdict = await self._policy.review(user_q, sql_artifacts, config=config)

        while _should_trigger_revision(verdict, rev_round, plan.max_review_rounds):
            await emit_progress_status(
                "MULTI_AGENT_HUB",
                f"复核发现豁免项，正在执行第 {rev_round + 1} 轮定向重算...",
                config,
            )
            directive = verdict.revision_directive
            assert directive is not None
            before_cnt = sum(a.row_count for a in sql_artifacts)
            before_amt = sum(a.total_amount for a in sql_artifacts)
            targets = _select_revision_subtasks(plan, directive)
            revised = await self._sql.run_parallel(
                targets,
                session_id=session_id,
                config=config,
                graph_clue=graph_clue,
                revision_directive=directive,
                round_index=rev_round + 1,
            )
            sql_artifacts = _merge_revised_artifacts(sql_artifacts, revised)
            after_cnt = sum(a.row_count for a in sql_artifacts)
            after_amt = sum(a.total_amount for a in sql_artifacts)
            rev_round += 1
            revision_notes.append(
                f"第 {rev_round} 轮复核打回重算（{directive.exclusion_criteria}）："
                f"记录 {before_cnt} → {after_cnt} 笔，金额 ¥{before_amt:,.2f} → ¥{after_amt:,.2f}"
            )
            trace.append(f"POLICY_REVIEW_REVISE:round={rev_round},criteria={directive.exclusion_criteria[:40]}")
            trace.append(f"SQL_AUDITOR_REVISION:round={rev_round},rows={after_cnt}")
            verdict = await self._policy.review(
                user_q,
                sql_artifacts,
                config=config,
                revision_round=rev_round,
                allow_revision=(rev_round < plan.max_review_rounds),
            )

        if rev_round >= plan.max_review_rounds and verdict.verdict == "REVISE":
            if scope is not None:
                scope.record_degradation(
                    "policy_reviewer",
                    f"复核打回重算已达轮次上限 ({plan.max_review_rounds}) 仍未收敛",
                    disclosure="临床豁免自动剔除未在限定轮次内收敛，以下结果可能包含待人工复核的合规样本",
                )
            trace.append(f"POLICY_REVIEW_UNCONVERGED:rounds={rev_round}")
            verdict = verdict.model_copy(update={"verdict": "PASS", "revision_directive": None})
        trace.append(f"POLICY_REVIEWER:risk={verdict.risk_level},verdict={verdict.verdict}")
        return sql_artifacts, verdict, revision_notes

    async def execute_hub(self, state: Dict[str, Any], config: Any = None) -> Dict[str, Any]:
        """L2 异构多专家协同主入口：串联图谱侦查、并发 SQL 核算与政策盲审闭环。

        1. 从 `metadata["execution_plan"]` 解析编排契约（缺失时自动兜底分类）；
        2. 在 `CompensationScope` 内依次执行可选图谱侧载、并发 `SQLAuditorSubagent` 与复核重算；
        3. 汇总多维明细、降级披露与引文台账，产出写入主图 `AuditState` 的状态补丁。
        """
        user_q = resolve_user_query(state)
        session_id = str(state.get("session_id") or "default")
        metadata = state.get("metadata") or {}
        raw_plan = metadata.get("execution_plan")
        plan = OrchestrationPlan.model_validate(raw_plan) if raw_plan else classify_execution_plan(user_q, metadata)
        trace: List[str] = [f"L2_HUB_INIT:{plan.reason}"]

        async with CompensationScope(session_id=session_id) as scope:
            if plan.requires_graph:
                await emit_progress_status("MULTI_AGENT_HUB", "正在执行关联图谱侦查...", config)
            graph_clue = (
                await self._run_graph_guarded(scope, user_q, config, trace)
                if plan.requires_graph
                else None
            )
            verdict = None
            revision_notes: List[str] = []
            await emit_progress_status(
                "MULTI_AGENT_HUB",
                f"正在并发核查 {len(plan.subtasks)} 个专项维度...",
                config,
            )
            sql_artifacts = await self._sql.run_parallel(
                plan.subtasks,
                session_id=session_id,
                config=config,
                graph_clue=graph_clue,
            )
            trace.append(f"SQL_AUDITOR_POOL:completed={len(sql_artifacts)}")
            if any(a.infra_error for a in sql_artifacts):
                return _build_l2_infra_circuit_break_patch(sql_artifacts, metadata, trace)
            if plan.requires_policy_review:
                await emit_progress_status(
                    "MULTI_AGENT_HUB",
                    "已完成初筛核算，正在进行临床与法规盲审复核...",
                    config,
                )
                sql_artifacts, verdict, revision_notes = await self._run_review_and_revision_loop(
                    user_q=user_q,
                    plan=plan,
                    sql_artifacts=sql_artifacts,
                    session_id=session_id,
                    config=config,
                    graph_clue=graph_clue,
                    trace=trace,
                    scope=scope,
                )
            for art in sql_artifacts:
                if not art.validated:
                    scope.record_degradation(
                        f"sql_auditor:{art.subtask_id}",
                        art.error or "专项 SQL 核算未通过校验",
                        disclosure=f"专项「{art.focus_title}」未完成有效核算，汇总结果不含该维度",
                    )
                    trace.append(f"SQL_AUDITOR_UNVALIDATED:{art.subtask_id}")
        await emit_progress_status("MULTI_AGENT_HUB", "正在汇总多维明细与引文台账...", config)

        merged = _merge_sql_artifacts(sql_artifacts)
        summary_md, methodology = _build_hub_summary_and_methodology(
            sql_artifacts,
            verdict,
            plan,
            revision_notes=revision_notes,
            degraded_steps=scope.degraded_steps,
        )

        patch: Dict[str, Any] = {
            **merged,
            "tasks": [st.focus_title for st in plan.subtasks],
            "methodology": methodology,
            "temp_table": graph_clue.temp_table if graph_clue else state.get("temp_table"),
            "error_log": None if merged["sql_validated"] else "L2_SQL_UNVALIDATED",
            "messages": [AIMessage(content=summary_md)],
            "execution_trace": trace,
        }
        if scope.degraded_steps:
            patch["degraded_steps"] = [step.model_dump() for step in scope.degraded_steps]
        hub_citations = _collect_hub_citations(sql_artifacts, verdict)
        if hub_citations:
            patch["retrieved_citations"] = hub_citations
        return patch


multi_agent_hub = MultiAgentHubOrchestrator()
