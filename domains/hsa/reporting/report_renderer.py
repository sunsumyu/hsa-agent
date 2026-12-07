"""
app/report_renderer.py
======================
[企业级可复用模块] 确定性审计报告渲染器

解决问题：
    让 LLM 生成完整的长篇结构化报告，极易在复杂任务下发生"物理截断"，
    导致报告不完整，Judge 全面扣分。核心矛盾：LLM 擅长语义推理，不擅长
    控制输出长度和结构一致性。

设计思路（来自 Anthropic/Vellum 最佳实践）：
    "将数据过滤、报告拼接等完全交给确定性 Python 代码；
     只让 LLM 负责它最擅长的语义分析。"

五章节分工：
    第一章 审计任务    ← 直接来自 user_question（确定性）
    第二章 核查口径    ← 从 sql_query / table_info 生成（确定性）
    第三章 核查数据发现 ← 从 raw_data 生成 Markdown 表格（确定性）
    第四章 核查结论    ← LLM 输出（仅此处，约 150~300 字）
    第五章 风险评级    ← 从金额/条数阈值计算（确定性）

设计原则：
    - 零业务依赖：不 import 任何审计、医保相关模块
    - 输出可预期：同等输入必然产生同等结构的报告
    - LLM 职责最小化：只有第四章节需要 LLM，其余全部确定性生成

使用方式：
    from domains.hsa.reporting.report_renderer import AuditReportRenderer

    renderer = AuditReportRenderer()
    report = renderer.render(
        user_question="核查是否存在重复住院...",
        sql_query="SELECT ...",
        raw_data=[{"psn_no": "xxx", "amount": 1234.0}, ...],
        llm_conclusion="经分析，发现 3 名患者存在跨院重复住院行为...",
        total_amount=12500.0,
        finding_count=3,
        policy_basis="《医保基金监管条例》第十五条",
    )
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Dict, Any, Optional
from datetime import datetime
from loguru import logger


# ──────────────────────────────────────────────────────────
from domains.hsa.reporting.policy_matcher import (
    match_policies,
    match_oral_policy,
    build_zero_finding_boundary,
    build_positive_finding_boundary,
    match_visualization,
    build_actionable_steps,
)


# 风险等级阈值配置（可在实例化时覆盖）
# ──────────────────────────────────────────────────────────
DEFAULT_RISK_THRESHOLDS = {
    "high": {"min_amount": 50_000, "min_count": 10},
    "medium": {"min_amount": 10_000, "min_count": 3},
    # 低于 medium 阈值则为"低"风险
}

# 每条证据记录展示的最大条数
DEFAULT_MAX_EVIDENCE_ROWS = 10

# 证据表格中不展示的敏感字段（脱敏处理）
SENSITIVE_FIELDS = {"psn_name", "certno", "phone", "addr", "org_name", "fixmedins_name", "id_card", "tel"}


def _format_dynamic_policy_tag(rec: Dict[str, Any], include_internal_metadata: bool = False) -> str:
    title = str(rec.get("law_title") or "").strip()
    art = str(rec.get("article_num") or "").strip()
    cid = str(rec.get("citation_id") or "").strip()
    label = f"《{title}》{art}" if title else str(rec.get("source_doc") or "法规条款").strip()
    if not include_internal_metadata:
        return label
    return f"[向量库实查] {label}（ID: {cid}）"


def _apply_citation_guardrail(
    policy_basis: Optional[str],
    llm_conclusion: str,
    audit_metadata: Optional[Dict[str, Any]],
    include_internal_metadata: bool = False,
) -> tuple[str, str, Dict[str, Any]]:
    """执行 System 2 法条引文核验门禁并标注第一章政策依据来源（默认用户视图隐藏内部技术标签）。"""
    from app.core.guardrails.citation_guardrail import enforce_citation_grounding
    from app.core.rag.citation_ledger import (
        build_policy_registry_citations,
        merge_citation_ledgers,
    )

    retrieved = [r for r in ((audit_metadata or {}).get("retrieved_citations") or []) if isinstance(r, dict)]
    static_records = [r.model_dump(mode="json") for r in build_policy_registry_citations(policy_basis or "")]
    full_ledger = merge_citation_ledgers(retrieved, static_records or None)
    guard_res = enforce_citation_grounding(
        llm_conclusion, full_ledger, strict=True, include_internal_metadata=include_internal_metadata
    )
    conclusion_out = guard_res.sanitized_text
    if guard_res.faithfulness_warnings:
        logger.warning(f"[ReportRenderer] 法条数值忠实度复核提示: {guard_res.faithfulness_warnings}")
        if include_internal_metadata:
            conclusion_out += "\n\n> ⚠️ **[法条数值忠实度复核提示]**：" + "；".join(guard_res.faithfulness_warnings)

    dynamic_hits = [r for r in full_ledger if r.get("source_type") in {"law_rag", "vector_rag"}]
    parts = [_format_dynamic_policy_tag(r, include_internal_metadata=include_internal_metadata) for r in dynamic_hits]
    if policy_basis:
        parts.append(f"[静态规则兜底] {policy_basis}" if include_internal_metadata else policy_basis)
    tagged_policy = "；".join(parts)

    updated_meta = {
        **dict(audit_metadata or {}),
        "verified_citation_count": len(guard_res.verified_ids),
        "blocked_citation_count": len(guard_res.blocked_citations),
        "citation_faithfulness_warnings": list(guard_res.faithfulness_warnings),
        "retrieved_citations": full_ledger,
    }
    try:
        from app.core.rag.citation_store import citation_store

        citation_store.save_many(full_ledger)
    except Exception as exc:
        logger.debug(f"[ReportRenderer] citation_store persist skipped: {exc}")
    return tagged_policy, conclusion_out, updated_meta


@dataclass
class RenderedReport:
    """渲染结果容器"""
    markdown: str              # 完整的五章节 Markdown 报告
    summary: str               # 摘要（第四章节的前 200 字）
    risk_level: str            # 高 / 中 / 低
    total_amount: float
    finding_count: int
    audit_metadata: Dict[str, Any] = field(default_factory=dict) # [V156.0] 审计元数据
    sanitized_conclusion: str = ""
    rendered_at: str = field(default_factory=lambda: datetime.now().isoformat())


class AuditReportRenderer:
    """
    确定性五章节审计报告渲染器。

    核心价值：
        用确定性 Python 代码生成报告骨架（4章），
        只有"核查结论"（第4章）需要 LLM 介入，
        从根本上消灭报告截断问题。
    """

    def __init__(
        self,
        risk_thresholds: Optional[Dict] = None,
        max_evidence_rows: int = DEFAULT_MAX_EVIDENCE_ROWS,
        sensitive_fields: Optional[set] = None,
    ):
        self.risk_thresholds = risk_thresholds or DEFAULT_RISK_THRESHOLDS
        self.max_evidence_rows = max_evidence_rows
        self.sensitive_fields = sensitive_fields or SENSITIVE_FIELDS

    # ──────────────────────────────────────────────────────
    # 核心能力：数据预处理与校验 [V150.0]
    # ──────────────────────────────────────────────────────

    def clean_and_parse_raw_data(self, raw_data_str: Any) -> List[Dict[str, Any]]:
        """[Seam 接缝委托] 委托给专职的数据清洗与多轨自愈深模块 RawDataSanitizer"""
        from app.data.raw_data_sanitizer import RawDataSanitizer
        return RawDataSanitizer.sanitize_and_parse(raw_data_str)

    def prepare_conclusion_prompt(
        self,
        user_question: str,
        methodology: str,
        execution_trace: List[str],
        hard_count: int,
        hard_sum: float,
        rewritten_question: Optional[str] = None,
        is_restricted: bool = False,
        retrieved_citations: Optional[List[Dict[str, Any]]] = None,
    ) -> str:
        """[Matt Pocock Deep Module] 构造事实强制对齐且逻辑白盒化之 LLM Prompt，委托给专职深模块"""
        from domains.hsa.reporting.conclusion_prompt_builder import build_conclusion_prompt
        return build_conclusion_prompt(
            user_question=user_question,
            methodology=methodology,
            execution_trace=execution_trace,
            hard_count=hard_count,
            hard_sum=hard_sum,
            rewritten_question=rewritten_question,
            is_restricted=is_restricted,
            retrieved_citations=retrieved_citations,
        )

    def _extract_boundary_from_raw_data(self, raw_data_str: Any) -> tuple[Optional[int], Optional[str], Optional[str]]:
        """[Matt Pocock Deep Module] 委托给专职的数据清洗与自愈深模块提取时空扫描边界"""
        from app.data.raw_data_sanitizer import RawDataSanitizer
        return RawDataSanitizer.extract_scan_boundary(raw_data_str)


    def _resolve_finding_totals(
        self,
        raw_data: List[Dict[str, Any]],
        llm_conclusion: str,
        total_amount: Optional[float],
        finding_count: Optional[int],
    ) -> tuple[float, int, str]:
        if not raw_data:
            resolved_amt = float(total_amount) if total_amount is not None else 0.0
            resolved_cnt = int(finding_count) if finding_count is not None else 0
            if resolved_amt == 0 and (not llm_conclusion or len(llm_conclusion.strip()) < 10):
                llm_conclusion = "经物理穿透核查，在当前过滤条件下未发现符合特征的异常记录。"
            return resolved_amt, resolved_cnt, llm_conclusion
        resolved_amt = float(total_amount) if total_amount is not None else self._calc_total_amount(raw_data)
        resolved_cnt = int(finding_count) if finding_count is not None else len(raw_data)
        return resolved_amt, resolved_cnt, llm_conclusion

    def _append_conclusion_enhancements(
        self,
        llm_conclusion: str,
        user_question: str,
        sql_query: Optional[str],
        methodology: Optional[str],
        finding_count: int,
        total_records: Optional[int],
        min_time: Optional[str],
        max_time: Optional[str],
        table_info: Optional[str],
        is_restricted: bool,
        include_internal_metadata: bool = False,
    ) -> str:
        from domains.hsa.reporting.business_column_mapper import map_table_label

        display_table = table_info if include_internal_metadata else map_table_label(table_info)
        if finding_count == 0:
            llm_conclusion += build_zero_finding_boundary(
                user_question, total_records, min_time, max_time, display_table,
                is_restricted=is_restricted,
                include_internal_metadata=include_internal_metadata,
            )
        else:
            if include_internal_metadata:
                llm_conclusion += build_positive_finding_boundary(
                    user_question=user_question,
                    sql_query=sql_query,
                    finding_count=finding_count,
                )
        if include_internal_metadata:
            llm_conclusion += match_visualization(user_question, finding_count)
        return llm_conclusion + build_actionable_steps(include_internal_metadata=include_internal_metadata)

    def _assemble_restricted_notice(
        self,
        user_question: str,
        policy_basis: Optional[str],
        llm_conclusion: str,
        audit_metadata: Dict[str, Any],
        include_internal_metadata: bool,
    ) -> str:
        """核查未完成/执行失败时输出明确错误告知，不拼装正式稽核报告。"""
        admin_name = self._get_admin_name(audit_metadata.get("tenant_id"))
        reason_text = (llm_conclusion or "").strip() or (
            "本次核查未能完成，未取得有效数据结果，因此未产出确切违规结论。尚无法判定是否存在违规。"
        )
        if "尚无法判定是否存在违规" not in reason_text:
            reason_text = f"{reason_text}\n\n尚无法判定是否存在违规。"
        lines = [
            "# ❌ 核查未能完成",
            "",
            f"> **执行主体**：{admin_name}  | **生成时间**：{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}  | **核查状态**：❌ 执行失败 / 未取得有效数据结果  | **风险评定**：无法评定",
            "",
            "本次核查在数据取证阶段未能成功完成，**未生成正式稽核报告**。",
            "",
            "## 核查任务",
            "",
            user_question,
            "",
        ]
        if policy_basis:
            lines += [f"**参考政策依据**：{policy_basis}", ""]
        lines += [
            "## 错误说明与处理建议",
            "",
            reason_text,
            "",
            self._chapter6_traceability(audit_metadata, include_internal_metadata=include_internal_metadata),
        ]
        return "\n".join(lines)

    def _assemble_markdown(
        self,
        sections: List[str],
        tenant_id: Optional[str],
        table_info: Optional[str],
        include_internal_metadata: bool,
    ) -> str:
        from domains.hsa.reporting.business_column_mapper import map_table_label

        admin_name = self._get_admin_name(tenant_id)
        display_scope = table_info if (include_internal_metadata and table_info) else map_table_label(table_info)
        return (
            f"# 📋 医保专项稽核报告\n\n"
            f"> **执行主体**：{admin_name}  "
            f"| **生成时间**：{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}  "
            f"| **数据范围**：{display_scope}\n\n"
            + "\n\n".join(sections)
        )

    def render(
        self,
        user_question: str,
        llm_conclusion: str,
        raw_data: Optional[List[Dict[str, Any]]] = None,
        sql_query: Optional[str] = None,
        sql_history: Optional[List[str]] = None,
        table_info: Optional[str] = None,
        total_amount: Optional[float] = None,
        finding_count: Optional[int] = None,
        policy_basis: Optional[str] = None,
        execution_trace: Optional[List[str]] = None,
        methodology: Optional[str] = None,
        audit_metadata: Optional[Dict[str, Any]] = None,
        semantic_alignment: Optional[Dict[str, Any]] = None,
        raw_data_str: Optional[str] = None,
        is_restricted: bool = False,
        format_preference: Optional[str] = None,
        include_internal_metadata: bool = False,
        business_scope: Optional[str] = None,
    ) -> RenderedReport:
        """生成完整的六章节审计报告。"""
        from app.core.security.data_masker import mask_audit_data

        raw_data = mask_audit_data(raw_data or [])
        execution_trace = execution_trace or []
        total_records, min_time, max_time = self._extract_boundary_from_raw_data(raw_data_str)

        detected_policy = match_policies(user_question)
        policy_basis = f"{policy_basis}；{detected_policy}" if policy_basis else detected_policy
        policy_basis += match_oral_policy(user_question)

        total_amount, finding_count, llm_conclusion = self._resolve_finding_totals(
            raw_data, llm_conclusion, total_amount, finding_count
        )
        policy_basis, llm_conclusion, updated_meta = _apply_citation_guardrail(
            policy_basis, llm_conclusion, audit_metadata, include_internal_metadata=include_internal_metadata
        )
        sanitized_conclusion = llm_conclusion
        if not is_restricted:
            llm_conclusion = self._append_conclusion_enhancements(
                llm_conclusion, user_question, sql_query, methodology, finding_count,
                total_records, min_time, max_time, table_info, is_restricted,
                include_internal_metadata=include_internal_metadata,
            )
        risk_level = "无法评定" if is_restricted else self._calc_risk_level(total_amount, finding_count)

        if is_restricted:
            full_markdown = self._assemble_restricted_notice(
                user_question=user_question,
                policy_basis=policy_basis,
                llm_conclusion=llm_conclusion,
                audit_metadata=updated_meta,
                include_internal_metadata=include_internal_metadata,
            )
            summary = llm_conclusion.strip()[:200] + ("..." if len(llm_conclusion.strip()) > 200 else "")
            return RenderedReport(
                markdown=full_markdown,
                summary=summary,
                risk_level=risk_level,
                total_amount=total_amount,
                finding_count=finding_count,
                audit_metadata=updated_meta,
                sanitized_conclusion=sanitized_conclusion,
            )

        sections = [
            self._chapter1_task(user_question, policy_basis),
            self._chapter2_scope(sql_query, table_info, execution_trace, methodology, sql_history, semantic_alignment, user_question, is_restricted=is_restricted, include_internal_metadata=include_internal_metadata, business_scope=business_scope),
            self._chapter3_findings(raw_data, total_amount, finding_count, is_restricted=is_restricted, format_preference=format_preference, include_internal_metadata=include_internal_metadata, sql_query=sql_query),
            self._chapter4_conclusion(llm_conclusion, is_restricted=is_restricted),
            self._chapter5_risk(
                risk_level,
                total_amount,
                finding_count,
                is_restricted=is_restricted,
                has_amount_column=(not raw_data or self._has_amount_column(raw_data)),
            ),
            self._chapter6_traceability(updated_meta, include_internal_metadata=include_internal_metadata),
        ]
        full_markdown = self._assemble_markdown(sections, updated_meta.get("tenant_id"), table_info, include_internal_metadata)
        summary = llm_conclusion.strip()[:200] + ("..." if len(llm_conclusion.strip()) > 200 else "")
        return RenderedReport(
            markdown=full_markdown,
            summary=summary,
            risk_level=risk_level,
            total_amount=total_amount,
            finding_count=finding_count,
            audit_metadata=updated_meta,
            sanitized_conclusion=sanitized_conclusion,
        )

    # ──────────────────────────────────────────────────────
    # 各章节渲染（私有方法）
    # ──────────────────────────────────────────────────────

    def _chapter1_task(self, question: str, policy_basis: Optional[str]) -> str:
        lines = ["## 一、审计任务", "", question, ""]
        if policy_basis:
            lines += [f"**政策依据**：{policy_basis}", ""]
        return "\n".join(lines)

    def _chapter2_scope(
        self,
        sql: Optional[str],
        table_info: Optional[str],
        trace: List[str],
        methodology: Optional[str] = None,
        sql_history: Optional[List[str]] = None,
        semantic_alignment: Optional[Dict[str, Any]] = None,
        user_question: Optional[str] = None,
        is_restricted: bool = False,
        include_internal_metadata: bool = False,
        business_scope: Optional[str] = None,
    ) -> str:
        """[Matt Pocock Deep Module] 委托给专职的核查口径排版深模块"""
        from domains.hsa.reporting.scope_section_builder import build_scope_section
        return build_scope_section(
            sql=sql,
            table_info=table_info,
            trace=trace,
            methodology=methodology,
            sql_history=sql_history,
            semantic_alignment=semantic_alignment,
            user_question=user_question,
            is_restricted=is_restricted,
            include_internal_metadata=include_internal_metadata,
            business_scope=business_scope,
        )

    def _chapter3_findings(
        self,
        raw_data: List[Dict],
        total_amount: float,
        finding_count: int,
        is_restricted: bool = False,
        format_preference: Optional[str] = None,
        include_internal_metadata: bool = False,
        sql_query: Optional[str] = None,
    ) -> str:
        """[Matt Pocock Deep Module] 委托给专职的数据发现表格排版深模块"""
        from domains.hsa.reporting.findings_section_builder import build_findings_section
        return build_findings_section(
            raw_data=raw_data,
            total_amount=total_amount,
            finding_count=finding_count,
            is_restricted=is_restricted,
            format_preference=format_preference,
            max_evidence_rows=self.max_evidence_rows,
            sensitive_fields=self.sensitive_fields,
            include_internal_metadata=include_internal_metadata,
            sql_query=sql_query,
        )

    def _chapter4_conclusion(self, llm_text: str, is_restricted: bool = False) -> str:
        if not llm_text or not llm_text.strip():
            llm_text = (
                "本次核查未完成，未产出确切结论，尚无法判定是否存在违规。"
                if is_restricted
                else "（本次核查未发现异常，或数据不足以支撑结论判断。）"
            )
        return "\n".join(["## 四、核查结论", "", llm_text.strip(), ""])

    def _chapter5_risk(
        self,
        risk_level: str,
        total_amount: float,
        finding_count: int,
        is_restricted: bool = False,
        has_amount_column: bool = True,
    ) -> str:
        """[Matt Pocock Deep Module] 委托给专职的审计风险评估与评级深模块"""
        from domains.hsa.reporting.traceability_section_builder import build_risk_section
        return build_risk_section(
            risk_level=risk_level,
            total_amount=total_amount,
            finding_count=finding_count,
            is_restricted=is_restricted,
            has_amount_column=has_amount_column,
        )

    def _chapter6_traceability(
        self,
        metadata: Dict[str, Any],
        include_internal_metadata: bool = False,
    ) -> str:
        """[Matt Pocock Deep Module] 委托给专职的审计溯源存证排版深模块"""
        from domains.hsa.reporting.traceability_section_builder import build_traceability_section
        return build_traceability_section(
            metadata,
            include_internal_metadata=include_internal_metadata,
        )

    # ──────────────────────────────────────────────────────
    # 工具方法（薄包装与兼容委托）
    # ──────────────────────────────────────────────────────

    _AMOUNT_KEYS = (
        "medfee_sumamt",
        "det_item_fee_sumamt",
        "fund_pay_sumamt",
        "hifp_pay",
        "amount",
        "total_amount",
        "total_fee",
        "amt",
        "sum_medfee_sumamt",
        "sum_fund_pay_sumamt",
        "sum_hifp_pay",
    )

    def _has_amount_column(self, raw_data: List[Dict]) -> bool:
        """判断结果集中是否包含任何金额字段，避免无金额列时误报 ¥0.00"""
        return any(key in row for row in raw_data for key in self._AMOUNT_KEYS)

    def _calc_total_amount(self, raw_data: List[Dict]) -> float:
        """从数据中自动计算金额汇总"""
        total = 0.0
        for row in raw_data:
            for key in self._AMOUNT_KEYS:
                if key in row:
                    try:
                        total += float(row[key] or 0)
                        break
                    except (ValueError, TypeError) as exc:
                        logger.debug(f"[AuditReportRenderer] Row amount parse skipped for key={key}: {exc}")
        return total

    def _calc_risk_level(self, total_amount: float, finding_count: int) -> str:
        """根据阈值配置计算风险等级"""
        from domains.hsa.reporting.traceability_section_builder import calculate_risk_level
        return calculate_risk_level(total_amount, finding_count, self.risk_thresholds)

    def _get_admin_name(self, tenant_id: Optional[str]) -> str:
        """[V162.2] 将租户 ID 转换为行政主体名称"""
        from domains.hsa.reporting.traceability_section_builder import resolve_admin_name
        return resolve_admin_name(tenant_id)



# Backward-compatible alias, delegates to DI container
from app.core.container import LazyProxy

report_renderer = LazyProxy("report_renderer")
