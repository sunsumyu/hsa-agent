"""
app/reporting/reporter_node_orchestrator.py
===========================================
[Matt Pocock Deep Module & SSOT]
报告节点执行协同器 (ReporterNodeOrchestrator)。

核心职责：
1. 直通汇编分流：识别 metadata 中的 synthesis_done，直通组装阶段性底稿与便签回溯结果；
2. 原始证据解析与客观统计度量计算 (AuditMetricEvaluator)；
3. 结论自愈与仲裁 (conclusion_orchestrator)；
4. 结构化报告多格式与偏好渲染 (report_renderer)；
5. 语义对齐防偏离核验 (booster.verify_semantic_alignment)；
6. 轮次生命周期提交补丁装配 (turn_lifecycle)。
"""

from typing import Dict, Any, Optional
from loguru import logger
from langchain_core.messages import AIMessage

from app.core.booster import booster
from app.core.registry.schema_registry import schema_registry
from domains.hsa.reporting.report_renderer import report_renderer
from domains.hsa.reporting.audit_metric_evaluator import AuditMetricEvaluator
from domains.hsa.reporting.conclusion_orchestrator import resolve_conclusion
from domains.hsa.reporting.turn_lifecycle import (
    resolve_format_preference,
    extract_key_entities,
    create_turn_commit_patch,
)


def _guard_synthesis_response(
    rendered_content: str,
    state: Dict[str, Any],
    user_query: str,
) -> str:
    """对 synthesis_done 直通响应执行 System 2 法条引文核验。"""
    from app.core.guardrails.citation_guardrail import enforce_citation_grounding
    from app.core.rag.citation_ledger import (
        build_policy_registry_citations,
        merge_citation_ledgers,
    )
    from domains.hsa.reporting.policy_matcher import match_policies

    retrieved = [r for r in (state.get("retrieved_citations") or []) if isinstance(r, dict)]
    matched = match_policies(user_query)
    if isinstance(matched, list):
        static_policy = "; ".join(str(x) for x in matched if x)
    else:
        static_policy = str(matched or "")
    static_records = [r.model_dump(mode="json") for r in build_policy_registry_citations(static_policy)]
    full_ledger = merge_citation_ledgers(retrieved, static_records or None)
    return enforce_citation_grounding(rendered_content, full_ledger, strict=True).sanitized_text


def handle_synthesis_bypass(state: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """
    [SPEC-227] 直通底稿/便签/回溯/经验沉淀渲染。
    若 metadata 中包含 synthesis_done，直接组装最终回复并生成空度量生命周期提交补丁。
    """
    metadata = state.get("metadata") or {}
    if not metadata.get("synthesis_done"):
        return None

    rendered_content = metadata.get("direct_response")
    if not rendered_content:
        messages = state.get("messages", [])
        last_ai = next((m for m in reversed(messages) if isinstance(m, AIMessage)), None)
        rendered_content = str(getattr(last_ai, "content", "")) if last_ai else "核查完成"

    current_q = state.get("current_turn_query") or metadata.get("user_question") or "医保审计任务"
    guarded_content = _guard_synthesis_response(str(rendered_content), state, current_q)

    commit_patch = create_turn_commit_patch(
        state=state,
        user_query=current_q,
        summary_conclusion=guarded_content[:150],
        hard_count=0,
        hard_sum=0.0,
        key_entities=[],
        core_sql=state.get("sql_query", "")
    )

    return {
        "messages": [AIMessage(content=guarded_content)],
        **commit_patch
    }


def reconcile_evidence_counts(parsed_count: int, evidence_row_count: Optional[int]) -> Optional[str]:
    """
    [证据对账] 双源交叉核对: 证据通道可解析行数 (extractor 侧写入) vs 解析实得行数 (sanitizer 侧产出)。
    返回告警消息; 一致或通道计数缺失（旧会话兼容）返回 None。
    审计语义: 数字可以少算(可复核留痕), 不可以编造(污染对账)。
    """
    if evidence_row_count is None:
        return None
    if parsed_count < int(evidence_row_count):
        lost = int(evidence_row_count) - parsed_count
        return (
            f"通道记录 {evidence_row_count} 行, 解析实得 {parsed_count} 行 "
            f"(丢失 {lost} 行) — 建议人工复核"
        )
    return None


def _resolve_effective_conclusion(rendered: Any, fallback: str) -> str:
    """优先提取经引文门禁净化后的结论，兼容未提供该字段的渲染对象或测试桩。"""
    raw_sanitized = getattr(rendered, "sanitized_conclusion", None)
    if isinstance(raw_sanitized, str) and raw_sanitized:
        return raw_sanitized
    raw_summary = getattr(rendered, "summary", None)
    if isinstance(raw_summary, str) and raw_summary:
        return raw_summary
    return fallback


def _build_report_audit_metadata(state: Dict[str, Any]) -> Dict[str, Any]:
    """合并末条 AI 消息元数据与检索引用台账。"""
    messages = state.get("messages", [])
    last_ai = next((m for m in reversed(messages) if isinstance(m, AIMessage)), None)
    return {
        **dict(getattr(last_ai, "additional_kwargs", {}) or {}),
        "retrieved_citations": list(state.get("retrieved_citations") or []),
    }


def _verify_semantic_alignment(
    state: Dict[str, Any], effective_conclusion: str, is_restricted: bool
) -> Optional[str]:
    """在非受限结论下校验报告语义与 SQL 逻辑是否一致，失配时返回告警文本。"""
    if is_restricted:
        return None
    is_aligned, reason = booster.verify_semantic_alignment(state.get("sql_query"), effective_conclusion)
    if not is_aligned:
        logger.warning("🚨 [SEMANTIC_MISMATCH] 报告语义偏离")
        return f"报告语义与底层查询口径存在差异，请人工复核：{reason or '部分结论缺少对应查询字段支撑'}"
    return None


def _append_report_notices(rendered: Any, notices: list[str]) -> None:
    """将确定性对账与语义校验告警显式追加到报告末尾，避免仅停留在日志中。"""
    clean_notices = [n.strip() for n in notices if n and n.strip()]
    if not clean_notices or not hasattr(rendered, "markdown"):
        return
    block = "\n\n> ⚠️ **数据核对提示**：" + "；".join(clean_notices)
    rendered.markdown = f"{rendered.markdown}{block}"


async def orchestrate_standard_report(
    state: Dict[str, Any],
    config: Any,
    max_retries: int = 1
) -> Dict[str, Any]:
    """常规物理取证场景下的报告组装生命周期。

    步骤：1) 解析原始数据 -> 2) AuditMetricEvaluator 确定性提取条数与总金额 -> 3) 双源行数对账告警
    -> 4) resolve_conclusion 生成并自愈结论摘要 -> 5) report_renderer 五章节渲染与引文门禁
    -> 6) 语义一致性核验与轮次提交补丁生成。
    """
    raw_data_list = report_renderer.clean_and_parse_raw_data(state.get("raw_data"))
    hard_count, hard_sum = AuditMetricEvaluator.extract_report_totals(
        raw_data_list, sql=state.get("sql_query")
    )

    reconcile_msg = reconcile_evidence_counts(len(raw_data_list), state.get("evidence_row_count"))
    if reconcile_msg:
        logger.warning(f"🚨 [EVIDENCE_RECONCILE] {reconcile_msg}")

    llm_conclusion, is_restricted = await resolve_conclusion(
        state=state,
        raw_data_list=raw_data_list,
        hard_count=hard_count,
        hard_sum=hard_sum,
        config=config,
        max_retries=max_retries,
    )

    metadata = state.get("metadata") or {}
    user_question = metadata.get("user_question") or "医保专项审计"
    rendered = report_renderer.render(
        user_question=user_question,
        llm_conclusion=llm_conclusion,
        raw_data=raw_data_list,
        sql_query=state.get("sql_query"),
        sql_history=state.get("sql_history", []),
        methodology=state.get("methodology", "基础核查逻辑"),
        business_scope=state.get("business_scope"),
        table_info=f"{schema_registry.get_main_table()}",
        total_amount=hard_sum,
        finding_count=hard_count,
        execution_trace=state.get("execution_trace") or [],
        audit_metadata=_build_report_audit_metadata(state),
        semantic_alignment=metadata.get("semantic_alignment"),
        raw_data_str=state.get("raw_data"),
        is_restricted=is_restricted,
        format_preference=resolve_format_preference(state),
    )

    effective_conclusion = _resolve_effective_conclusion(rendered, llm_conclusion)
    alignment_msg = _verify_semantic_alignment(state, effective_conclusion, is_restricted)
    _append_report_notices(rendered, [reconcile_msg or "", alignment_msg or ""])
    commit_patch = create_turn_commit_patch(
        state=state,
        user_query=user_question,
        summary_conclusion=effective_conclusion,
        hard_count=hard_count,
        hard_sum=hard_sum,
        key_entities=extract_key_entities(raw_data_list),
        core_sql=state.get("sql_query"),
    )

    from app.core.state_governance import NODE_WRITE_ALLOWLIST
    allowed = NODE_WRITE_ALLOWLIST["REPORTER"]
    patch = {
        "structured_report": rendered,
        "messages": [AIMessage(content=rendered.markdown)],
        **commit_patch,
    }
    return {k: v for k, v in patch.items() if k in allowed}


async def orchestrate_reporter_node(
    state: Dict[str, Any],
    config: Any,
    max_retries: int = 1
) -> Dict[str, Any]:
    """顶层 Reporter 节点统一编排入口：优先分流 `synthesis_done` 直通底稿，否则走标准取证渲染流程。"""
    logger.info(">>> [REPORTER] 正在执行渲染任务...")

    # 优先检查阶段性底稿直通分支
    bypass_result = handle_synthesis_bypass(state)
    if bypass_result is not None:
        return bypass_result

    # 执行标准审计报告渲染生命周期
    return await orchestrate_standard_report(state, config, max_retries=max_retries)
