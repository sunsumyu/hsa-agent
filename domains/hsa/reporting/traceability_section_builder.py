"""
app/reporting/traceability_section_builder.py
=============================================
[Matt Pocock Deep Module] 审计报告风险评估与可追溯存证凭证排版深模块。

职责内聚：
1. 风险评级卡片排版 (build_risk_section)
2. 审计可追溯性凭证排版 (build_traceability_section)
3. 租户与行政主体映射 (resolve_admin_name)
4. 多维风险等级裁定 (calculate_risk_level)
5. 防篡改数字存证指纹生成 (generate_evidence_fingerprint)
"""

from datetime import datetime
import hashlib
from typing import Any, Dict, List, Optional
from loguru import logger

# 默认风险评级阈值配置
DEFAULT_RISK_THRESHOLDS: Dict[str, Dict[str, Any]] = {
    "high": {"min_amount": 50_000, "min_count": 10},
    "medium": {"min_amount": 10_000, "min_count": 3},
}


def generate_evidence_fingerprint(trace_id: str, model_id: str, timestamp: Any) -> str:
    """
    生成确定性的数字存证签名 (简易版 16 位 MD5 指纹)
    """
    sign_base = f"{trace_id}-{model_id}-{timestamp}"
    signature = hashlib.md5(sign_base.encode("utf-8")).hexdigest()[:16].upper()
    return f"ARGUS-{signature}"


def resolve_admin_name(tenant_id: Optional[str]) -> str:
    """
    将租户 ID 转换为审计行政主体规范名称
    """
    if not tenant_id:
        return "Argus 智能审计中心"

    code = tenant_id.split("_")[1] if "_" in tenant_id else tenant_id
    prefix = tenant_id.split("_")[0] if "_" in tenant_id else ""

    mapping = {
        "310000": "上海市医疗保障局",
        "310100": "上海市医保中心 (地市级)",
        "310104": "徐汇区医疗保障局",
        "310115": "浦东新区医疗保障局",
    }

    base_name = mapping.get(code, f"行政代码 {code} 审计组")
    if prefix == "DIST":
        return f"【区县级】{base_name}"
    if prefix == "CITY":
        return f"【地市级】{base_name}"
    if prefix == "PROV":
        return f"【省级】{base_name}"
    return base_name


def calculate_risk_level(
    total_amount: float,
    finding_count: int,
    risk_thresholds: Optional[Dict[str, Any]] = None,
) -> str:
    """
    根据金额与发现条数阈值裁定综合风险等级 (高/中/低)
    """
    thresholds = risk_thresholds or DEFAULT_RISK_THRESHOLDS
    high = thresholds.get("high", {})
    medium = thresholds.get("medium", {})

    if (
        total_amount >= high.get("min_amount", float("inf"))
        or finding_count >= high.get("min_count", float("inf"))
    ):
        return "高"
    if (
        total_amount >= medium.get("min_amount", float("inf"))
        or finding_count >= medium.get("min_count", float("inf"))
    ):
        return "中"
    return "低"


def build_risk_section(
    risk_level: str,
    total_amount: float,
    finding_count: int,
    is_restricted: bool = False,
    has_amount_column: bool = True,
) -> str:
    """
    渲染第五章：风险评级表格（受限核查时不评级，避免 0 条/0 元被误判为“低风险”）
    """
    if is_restricted:
        return "\n".join([
            "## 五、风险评级",
            "",
            "| 维度 | 评估结果 |",
            "| :--- | :--- |",
            "| 综合风险等级 | ⚪ **无法评定（核查未完成）** |",
            "| 涉及金额 | — |",
            "| 发现条数 | — |",
            "",
        ])
    emoji_map = {"高": "🔴", "中": "🟡", "低": "🟢"}
    emoji = emoji_map.get(risk_level, "⚪")
    amount_display = (
        f"¥{total_amount:,.2f}"
        if (has_amount_column or total_amount > 0)
        else "—（未统计）"
    )
    return "\n".join([
        "## 五、风险评级",
        "",
        "| 维度 | 评估结果 |",
        "| :--- | :--- |",
        f"| 综合风险等级 | {emoji} **{risk_level}风险** |",
        f"| 涉及金额 | {amount_display} |",
        f"| 发现条数 | {finding_count} 条 |",
        "",
    ])


def _escape_md_cell(val: Any) -> str:
    """转义 Markdown 表格单元格中的管道符，防止畸形元数据破坏表格列结构。"""
    return str(val).replace("|", "\\|")


def build_citation_provenance_table(
    citations: List[Dict[str, Any]],
    *,
    include_internal_metadata: bool = False,
) -> str:
    """渲染法规与知识引文溯源核验台账表（输出 #cite:<id> 锚点及真实知识库原文件直达链接）。"""
    from app.core.rag.citation_store import (
        build_knowledge_base_file_url,
        resolve_knowledge_base_file,
        resolve_pdf_page_number,
    )

    rows = [c for c in (citations or []) if isinstance(c, dict) and c.get("citation_id")]
    if not rows:
        return ""
    if include_internal_metadata:
        labels = {"law_rag": "法规向量库 (law_rag)", "vector_rag": "知识向量库 (vector_rag)", "policy_registry": "静态规则库 (policy_registry)"}
    else:
        labels = {"law_rag": "国家医保法规原文库", "vector_rag": "业务知识文档库", "policy_registry": "国家医保监管政策库"}

    lines = ["### 法条与知识引文溯源台账", "", "| Citation ID | 来源类型 | 文档 / 页码 / 章节 | 内容哈希 |", "| :--- | :--- | :--- | :--- |"]
    for rec in rows:
        cid = _escape_md_cell(rec.get("citation_id", ""))
        src_type = str(rec.get("source_type") or "")
        origin = _escape_md_cell(labels.get(src_type, src_type or ("监管依据库" if not include_internal_metadata else "-")))

        raw_doc = str(rec.get("source_doc") or "-")
        if not include_internal_metadata and (raw_doc.startswith("configs/") or raw_doc.endswith(".yaml")):
            doc_display = str(rec.get("law_title") or "医保监管政策规则库")
        else:
            doc_display = raw_doc

        matched_file = resolve_knowledge_base_file(
            source_doc=raw_doc,
            law_title=str(rec.get("law_title") or ""),
        )
        resolved_page = rec.get("page_num")
        if matched_file and not resolved_page:
            resolved_page = resolve_pdf_page_number(
                matched_file,
                article_num=str(rec.get("article_num") or ""),
                section_path=str(rec.get("section_path") or ""),
            )
        parts = [doc_display]
        if resolved_page:
            parts.append(f"第{resolved_page}页")
        if rec.get("section_path"):
            parts.append(str(rec["section_path"]).strip())
        locator = " / ".join(_escape_md_cell(p) for p in parts if p)
        if matched_file:
            file_url = build_knowledge_base_file_url(matched_file, resolved_page)
            badge = f"第{resolved_page}页↗" if resolved_page else "原文↗"
            locator_cell = f"{locator} <sup>[[{badge}]]({file_url})</sup>"
        else:
            locator_cell = locator
        chash = _escape_md_cell(rec.get("content_hash") or "-")
        lines.append(f"| [`{cid}`](#cite:{cid}) | {origin} | {locator_cell} | `{chash}` |")
    return "\n".join(lines)


def _format_audit_timestamp(timestamp: Any) -> str:
    """将时间戳格式化为可读时间字符串，格式非法时返回空串。"""
    if not timestamp:
        return ""
    try:
        return datetime.fromtimestamp(timestamp).strftime("%Y-%m-%d %H:%M:%S")
    except (ValueError, TypeError, OverflowError, OSError) as exc:
        logger.debug(f"[TraceabilitySection] Audit timestamp format skipped: {exc}")
        return ""


def _build_internal_traceability_lines(metadata: Dict[str, Any], time_str: str) -> List[str]:
    """构建仅限管理员后台查看的内部运行元数据表格行。"""
    trace_id = str(metadata.get("trace_id") or "N/A")
    model_id = str(metadata.get("audit_model_id") or "Hybrid-Agent")
    latency = metadata.get("audit_latency_ms", 0)
    timestamp = metadata.get("audit_timestamp", 0)

    lines = ["| 审计元数据项 | 执行记录值 |", "| :--- | :--- |"]
    if time_str:
        lines.append(f"| 执行时间戳 | {time_str} |")
    lines.append(f"| 物理算力节点 | `{model_id}` |")
    lines.append(f"| 全链路 TraceID | `{trace_id}` |")
    if latency:
        lines.append(f"| 推理总耗时 | {latency:.1f} ms |")
    fingerprint = generate_evidence_fingerprint(trace_id, model_id, timestamp)
    lines.append(f"| 数字存证指纹 | `{fingerprint}` |")
    return lines


def build_traceability_section(
    metadata: Optional[Dict[str, Any]],
    *,
    include_internal_metadata: bool = False,
) -> str:
    """
    渲染第六章：审计可追溯性凭证。
    默认面向业务用户仅展示核查时间、有效追踪编号与法条引文溯源台账；
    仅当 include_internal_metadata=True 时展示算力节点/耗时/TraceID/指纹等内部运维指标。
    """
    if not metadata:
        return ""

    raw_trace = str(metadata.get("trace_id") or "").strip()
    has_valid_trace = bool(raw_trace) and raw_trace.upper() != "N/A"
    time_str = _format_audit_timestamp(metadata.get("audit_timestamp", 0))
    provenance_table = build_citation_provenance_table(
        metadata.get("retrieved_citations") or [],
        include_internal_metadata=include_internal_metadata,
    )

    if include_internal_metadata:
        lines = ["## 六、审计可追溯性凭证", ""]
        lines.extend(_build_internal_traceability_lines(metadata, time_str))
        if provenance_table:
            lines.extend(["", provenance_table])
        lines.append("")
        lines.append("> ⚠️ **审计申明**：本报告由 Argus 自动生成，所有执行指令均已通过逻辑合规性校验并记录于证据库。")
        return "\n".join(lines)

    user_rows: List[str] = []
    if time_str:
        user_rows.append(f"| 核查时间 | {time_str} |")
    if has_valid_trace:
        user_rows.append(f"| 报告追踪编号 | `{raw_trace}` |")

    if not user_rows and not provenance_table:
        return ""

    lines = ["## 六、审计可追溯性凭证", ""]
    if user_rows:
        lines.extend(["| 核查信息 | 记录值 |", "| :--- | :--- |", *user_rows])
    if provenance_table:
        if user_rows:
            lines.append("")
        lines.append(provenance_table)
    lines.append("")
    lines.append("> ⚠️ **审计申明**：本报告由 Argus 辅助生成，请结合原始业务明细与现场取证材料复核确认。")
    return "\n".join(lines)
