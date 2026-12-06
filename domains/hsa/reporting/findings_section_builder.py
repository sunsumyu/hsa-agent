"""
app/reporting/findings_section_builder.py
===========================================
[SPEC-227 / Matt Pocock Deep Module] 报告核查数据发现与表格排版深模块 (Findings Section Builder)

核心职责：
1. 审计事实指标透出：统一排版发现条数与涉案总金额；
2. 防御性空态自适应：精准区分“执行受限无数据”与“正常合规无异常记录”；
3. 数据隐私安全脱敏：敏感字段（手机号、证件号、姓名、地址等）统一脱敏为 ***；
4. 自适应多态展示排版：支持标准 Markdown 表格与 LIST 无序列表用户偏好；
5. 证据截断与固化声明：当检出数据超过展示上限时自动截断并添加存证说明。
"""

from __future__ import annotations
from typing import Any, Dict, List, Optional, Set

from domains.hsa.reporting.business_column_mapper import infer_sql_column_labels, map_column_label


DEFAULT_MAX_EVIDENCE_ROWS = 10
DEFAULT_SENSITIVE_FIELDS: Set[str] = {
    "psn_name", "certno", "phone", "addr", "org_name",
    "fixmedins_name", "id_card", "tel"
}


_CURRENCY_KEY_TOKENS = ("amt", "fee", "pay", "cost", "price", "amount")
_CURRENCY_LABEL_TOKENS = ("金额", "费用", "支付", "单价")


def _is_currency_column(key: str, display_header: str = "") -> bool:
    """判断当前列是否为金额维度，避免将数量/频次/分位数误格式化为人民币。"""
    kl = (key or "").lower()
    if any(tok in kl for tok in _CURRENCY_KEY_TOKENS):
        return True
    return any(tok in (display_header or "") for tok in _CURRENCY_LABEL_TOKENS)


def _format_cell_value(val: Any, key: str, sensitive_set: Set[str], display_header: str = "") -> str:
    """脱敏敏感字段并按列语义格式化数值单元格。"""
    if key in sensitive_set:
        return "***"
    if isinstance(val, float):
        return f"¥{val:,.2f}" if _is_currency_column(key, display_header) else f"{val:,.2f}"
    return str(val)


def build_findings_section(
    raw_data: List[Dict[str, Any]],
    total_amount: float,
    finding_count: int,
    is_restricted: bool = False,
    format_preference: Optional[str] = None,
    max_evidence_rows: int = DEFAULT_MAX_EVIDENCE_ROWS,
    sensitive_fields: Optional[Set[str]] = None,
    include_internal_metadata: bool = False,
    sql_query: Optional[str] = None,
) -> str:
    """
    构造第三章：核查数据发现。
    """
    sensitive_set = sensitive_fields if sensitive_fields is not None else DEFAULT_SENSITIVE_FIELDS
    if is_restricted:
        return "\n".join(["## 三、核查数据发现", "", "本次核查未完成，未取得有效明细数据，**尚无法判定是否存在违规**。", ""])

    lines = ["## 三、核查数据发现", "", f"**发现条数**：{finding_count} 条 ｜ **涉及金额**：¥{total_amount:,.2f}", ""]
    if not raw_data:
        lines.append("_在当前核查口径下，未检出符合条件的异常记录。_")
        return "\n".join(lines)

    rows = raw_data[:max_evidence_rows]
    headers = [k for k in rows[0].keys() if k not in sensitive_set] or list(rows[0].keys())
    sql_labels = {} if include_internal_metadata else infer_sql_column_labels(sql_query)
    raw_display_headers = [
        h if include_internal_metadata else (sql_labels.get(h.lower()) or map_column_label(h))
        for h in headers
    ]
    display_headers: List[str] = []
    seen_counts: Dict[str, int] = {}
    for dh in raw_display_headers:
        count = seen_counts.get(dh, 0) + 1
        seen_counts[dh] = count
        display_headers.append(dh if count == 1 else f"{dh} ({count})")

    if format_preference == "LIST":
        for idx, row in enumerate(rows, 1):
            parts = [f"**{dh}**: {_format_cell_value(row.get(h, ''), h, sensitive_set, dh)}" for h, dh in zip(headers, display_headers)]
            lines.append(f"- 序号 {idx}：{' ｜ '.join(parts)}")
    else:
        lines.extend(["| " + " | ".join(display_headers) + " |", "| " + " | ".join(["---"] * len(display_headers)) + " |"])
        for row in rows:
            cells = [_format_cell_value(row.get(h, ""), h, sensitive_set, dh) for h, dh in zip(headers, display_headers)]
            lines.append("| " + " | ".join(cells) + " |")

    # 页脚按「未展示的证据行数」计算：聚合结果中 finding_count 是各行计数之和，并不等于行数
    undisplayed_rows = len(raw_data) - len(rows)
    if undisplayed_rows > 0:
        lines.append(f"\n_（仅展示前 {len(rows)} 条，其余 {undisplayed_rows} 条已固化至证据库）_")
    return "\n".join(lines) + "\n"
