"""
domains/legal/documents/cross_doc_auditor.py
============================================
多文档交叉比对与法定要件覆盖率审计器 (Cross-Document Evidence Auditor)：
自动比对借条/主合同、补充协议、银行回单/送货单、微信催告等多份异构文书，识别：
1. 金额不一致与疑似“砍头息”交付不足（《民法典》第670条、第679条）；
2. 签约主体与收付款/签收主体跨文档背离（合同相对性风险）；
3. 履行/交付凭证早于基础合同签署日的时间倒挂；
4. 主从/补充协议之间的利率或“或裁或审”管辖条款冲突；
5. 对照 StatuteRegistry 法定构成要件计算全案证据覆盖率。
"""

from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional, Set, Tuple

from pydantic import BaseModel, Field

from domains.legal.agents.fact_extractor import extract_case_metrics
from domains.legal.documents.document_parser import (
    ParsedLegalDocument,
    extract_document_with_metadata,
    parse_legal_text_document,
)
from domains.legal.gates.lpr_table import normalize_date_str
from domains.legal.registry.statute_registry import statute_registry

_GENERIC_PARTY_TOKENS: Set[str] = {
    "原告", "被告", "出借人", "借款人", "买方", "卖方", "总包", "发包人",
    "承包人", "出租人", "承租人", "甲方", "乙方", "丙方",
    "出借人 / 权利人", "借款人 / 义务人",
}
_AGREEMENT_HINTS = ("借条", "借据", "欠条", "iou", "借款", "借贷", "合同", "主合同", "补充协议", "协议")
_FULFILLMENT_HINTS = ("转账", "回单", "流水", "收据", "付款", "送货", "签收", "验收", "支付")


class CrossDocInput(BaseModel):
    """单份待交叉审计的文书输入。"""

    filename: str
    content: str
    doc_role: Optional[str] = None


class CrossDocConflict(BaseModel):
    """多文档交叉比对检出的矛盾或风险项。"""

    conflict_type: Literal["AMOUNT_MISMATCH", "PARTY_MISMATCH", "DATE_INVERSION", "RATE_OR_CLAUSE_CONFLICT"]
    severity: Literal["高危", "中危"]
    docs_involved: List[str] = Field(default_factory=list)
    summary: str
    statute_basis: str


class ElementCoverageItem(BaseModel):
    """单个法定构成要件的证据覆盖状态。"""

    element_id: str
    element_name: str
    covered: bool
    matched_docs: List[str] = Field(default_factory=list)


class TimelineEvent(BaseModel):
    """按规范化日期升序排列的跨文档证据时间轴事件。"""

    date: str
    filename: str
    doc_role: str
    event_summary: str
    is_anomaly: bool = False


class CrossDocAuditResult(BaseModel):
    """多文档交叉审计与要件覆盖度综合报告。"""

    cause_of_action: str
    document_count: int
    conflicts: List[CrossDocConflict] = Field(default_factory=list)
    element_coverage: List[ElementCoverageItem] = Field(default_factory=list)
    coverage_ratio: float = 0.0
    timeline: List[TimelineEvent] = Field(default_factory=list)
    risk_summary: str


def _infer_doc_role(doc: CrossDocInput) -> str:
    if doc.doc_role in {"agreement", "fulfillment", "demand"}:
        return doc.doc_role
    head = f"{doc.filename} {(doc.content or '')[:120]}"
    if any(k in head for k in _FULFILLMENT_HINTS):
        return "fulfillment"
    if any(k in head for k in _AGREEMENT_HINTS):
        return "agreement"
    return "other"


def _concrete_parties(parsed: ParsedLegalDocument) -> Set[str]:
    return {p.strip() for p in parsed.parties if p and p.strip() not in _GENERIC_PARTY_TOKENS}


def _check_amount_conflicts(records: List[Dict[str, object]]) -> List[CrossDocConflict]:
    with_amt = [(r["filename"], r["role"], float(r["principal"])) for r in records if r["principal"]]
    if len(with_amt) < 2:
        return []

    ag_amts = [(fn, amt) for fn, role, amt in with_amt if role == "agreement"]
    ful_amts = [(fn, amt) for fn, role, amt in with_amt if role == "fulfillment"]
    conflicts: List[CrossDocConflict] = []

    if ag_amts and ful_amts:
        max_ag_fn, max_ag_val = max(ag_amts, key=lambda x: x[1])
        min_ful_fn, min_ful_val = min(ful_amts, key=lambda x: x[1])
        if max_ag_val > min_ful_val:
            diff = round(max_ag_val - min_ful_val, 2)
            conflicts.append(
                CrossDocConflict(
                    conflict_type="AMOUNT_MISMATCH",
                    severity="高危",
                    docs_involved=[max_ag_fn, min_ful_fn],
                    summary=(
                        f"疑似砍头息或实际交付不足：《{max_ag_fn}》载明金额 {max_ag_val:,.2f} 元，"
                        f"而《{min_ful_fn}》实际交付/回单金额仅 {min_ful_val:,.2f} 元（差额 {diff:,.2f} 元），"
                        "借款本金应以实际出借交付金额认定。"
                    ),
                    statute_basis="《中华人民共和国民法典》第六百七十条、第六百七十九条",
                )
            )
            return conflicts

    distinct = {amt for _, _, amt in with_amt}
    if len(distinct) > 1:
        names = [fn for fn, _, _ in with_amt]
        vals = " vs ".join(f"{fn}:{amt:,.2f}元" for fn, _, amt in with_amt)
        conflicts.append(
            CrossDocConflict(
                conflict_type="AMOUNT_MISMATCH",
                severity="高危",
                docs_involved=names,
                summary=f"多份证据载明标的金额不一致（{vals}），存在债权数额核对瑕疵。",
                statute_basis="《最高人民法院关于民事诉讼证据的若干规定》第八十五条",
            )
        )
    return conflicts


def _check_party_and_date_conflicts(records: List[Dict[str, object]]) -> List[CrossDocConflict]:
    conflicts: List[CrossDocConflict] = []
    ag_recs = [r for r in records if r["role"] == "agreement"]
    ful_recs = [r for r in records if r["role"] == "fulfillment"]

    if ag_recs and ful_recs:
        ag_parties: Set[str] = set()
        for r in ag_recs:
            ag_parties.update(r["parties"])  # type: ignore[arg-type]
        ful_parties: Set[str] = set()
        for r in ful_recs:
            ful_parties.update(r["parties"])  # type: ignore[arg-type]

        if ag_parties and ful_parties and ag_parties.isdisjoint(ful_parties):
            conflicts.append(
                CrossDocConflict(
                    conflict_type="PARTY_MISMATCH",
                    severity="高危",
                    docs_involved=[str(r["filename"]) for r in ag_recs[:1] + ful_recs[:1]],
                    summary=(
                        f"主体交叉背离：基础合同主体为 {', '.join(sorted(ag_parties))}，"
                        f"而交付/转账凭证主体为 {', '.join(sorted(ful_parties))}，缺少代付或授权委托说明。"
                    ),
                    statute_basis="《中华人民共和国民法典》第四百六十五条（合同相对性原则）",
                )
            )

        ag_dates = [d for r in ag_recs for d in r["dates"] if d]  # type: ignore[attr-defined]
        ful_dates = [(str(r["filename"]), d) for r in ful_recs for d in r["dates"] if d]  # type: ignore[attr-defined]
        if ag_dates and ful_dates:
            earliest_ag = min(ag_dates)
            for fn, f_date in ful_dates:
                if f_date < earliest_ag:
                    conflicts.append(
                        CrossDocConflict(
                            conflict_type="DATE_INVERSION",
                            severity="中危",
                            docs_involved=[str(ag_recs[0]["filename"]), fn],
                            summary=(
                                f"履约时间倒挂：履行凭证《{fn}》日期 ({f_date}) "
                                f"早于基础合同签署日期 ({earliest_ag})，需核验是否系既往债务抵扣或倒签文书。"
                            ),
                            statute_basis="《最高人民法院关于审理民间借贷案件适用法律若干问题的规定》第十五条",
                        )
                    )
                    break

    return conflicts


def _check_rate_and_forum_conflicts(records: List[Dict[str, object]]) -> List[CrossDocConflict]:
    conflicts: List[CrossDocConflict] = []
    rates = [(str(r["filename"]), float(r["rate"])) for r in records if r["rate"] is not None]
    distinct_rates = {rt for _, rt in rates}
    if len(distinct_rates) > 1:
        detail = "；".join(f"《{fn}》约定年利率 {rt}%" for fn, rt in rates)
        conflicts.append(
            CrossDocConflict(
                conflict_type="RATE_OR_CLAUSE_CONFLICT",
                severity="高危",
                docs_involved=[fn for fn, _ in rates],
                summary=f"利率条款跨文档冲突：{detail}，需明确补充协议是否变更原合同利率。",
                statute_basis="《中华人民共和国民法典》第五百四十三条（合同变更合意）",
            )
        )

    arb_docs = [str(r["filename"]) for r in records if "仲裁" in str(r["raw"])]
    court_docs = [str(r["filename"]) for r in records if "法院" in str(r["raw"])]
    if arb_docs and court_docs and set(arb_docs) != set(court_docs):
        conflicts.append(
            CrossDocConflict(
                conflict_type="RATE_OR_CLAUSE_CONFLICT",
                severity="中危",
                docs_involved=arb_docs[:1] + court_docs[:1],
                summary=(
                    f"争议解决方式冲突：《{arb_docs[0]}》约定仲裁，"
                    f"而《{court_docs[0]}》约定法院诉讼，可能导致‘或裁或审’条款效力争议。"
                ),
                statute_basis="《中华人民共和国仲裁法》第十六条及司法解释第七条",
            )
        )
    return conflicts


def _compute_element_coverage(
    records: List[Dict[str, object]],
    cause_of_action: str,
) -> Tuple[List[ElementCoverageItem], float]:
    schema = statute_registry.get_cause_of_action(cause_of_action)
    if not schema or not schema.essential_elements:
        return [], 1.0

    coverage: List[ElementCoverageItem] = []
    for el in schema.essential_elements:
        matched_docs: List[str] = []
        tokens = list(el.accepted_evidence_types) + [el.name]
        for rec in records:
            haystack = f"{rec['filename']} {rec['inferred_type']} {rec['raw']}"
            if any(tok in haystack or (len(tok) >= 2 and tok[:2] in haystack) for tok in tokens):
                matched_docs.append(str(rec["filename"]))
        coverage.append(
            ElementCoverageItem(
                element_id=el.element_id,
                element_name=el.name,
                covered=len(matched_docs) > 0,
                matched_docs=matched_docs,
            )
        )

    covered_cnt = sum(1 for item in coverage if item.covered)
    ratio = round(covered_cnt / len(coverage), 4)
    return coverage, ratio


def _build_evidence_timeline(
    records: List[Dict[str, object]],
    conflicts: List[CrossDocConflict],
) -> List[TimelineEvent]:
    inverted_files: Set[str] = set()
    for c in conflicts:
        if c.conflict_type == "DATE_INVERSION":
            inverted_files.update(c.docs_involved)

    events: List[TimelineEvent] = []
    for rec in records:
        dates = list(rec.get("dates") or [])
        if not dates:
            continue
        dt = str(min(dates))
        fn = str(rec["filename"])
        role = str(rec["role"])
        amt_note = f"金额 {float(rec['principal']):,.0f} 元" if rec.get("principal") else ""
        summary = f"{rec['inferred_type']}" + (f"（{amt_note}）" if amt_note else "")
        events.append(
            TimelineEvent(
                date=dt,
                filename=fn,
                doc_role=role,
                event_summary=summary,
                is_anomaly=(fn in inverted_files),
            )
        )
    events.sort(key=lambda ev: (ev.date, ev.filename))
    return events


def audit_cross_documents(
    docs: List[CrossDocInput],
    *,
    cause_of_action: str = "民间借贷纠纷",
) -> CrossDocAuditResult:
    """对多份关联法律文书与履行凭证执行交叉核验与构成要件覆盖度评估。"""
    records: List[Dict[str, object]] = []
    for doc in docs:
        parsed = parse_legal_text_document(doc.filename, doc.content)
        metrics = extract_case_metrics(doc.content or "")
        norm_dates = [d for d in (normalize_date_str(x) for x in parsed.dates) if d]
        records.append(
            {
                "filename": doc.filename,
                "role": _infer_doc_role(doc),
                "raw": doc.content or "",
                "inferred_type": parsed.inferred_type,
                "parties": _concrete_parties(parsed),
                "dates": norm_dates,
                "principal": metrics.get("principal_cny"),
                "rate": metrics.get("annual_interest_rate_pct"),
            }
        )

    conflicts: List[CrossDocConflict] = []
    conflicts.extend(_check_amount_conflicts(records))
    conflicts.extend(_check_party_and_date_conflicts(records))
    conflicts.extend(_check_rate_and_forum_conflicts(records))

    coverage, ratio = _compute_element_coverage(records, cause_of_action)
    timeline = _build_evidence_timeline(records, conflicts)
    if conflicts:
        risk_summary = f"共审计 {len(docs)} 份文书，检出 {len(conflicts)} 项跨文档矛盾/高危风险，法定要件覆盖率 {ratio * 100:.0f}%。"
    else:
        risk_summary = f"共审计 {len(docs)} 份文书，未发现跨文档金额/主体/日期矛盾，法定要件覆盖率 {ratio * 100:.0f}%。"

    return CrossDocAuditResult(
        cause_of_action=cause_of_action,
        document_count=len(docs),
        conflicts=conflicts,
        element_coverage=coverage,
        coverage_ratio=ratio,
        timeline=timeline,
        risk_summary=risk_summary,
    )


def audit_uploaded_files(
    file_blobs: List[Tuple[str, bytes]],
    *,
    cause_of_action: str = "民间借贷纠纷",
) -> Tuple[CrossDocAuditResult, List[Dict[str, Any]]]:
    """批量解包多份真实二进制文书/扫描件（PDF/DOCX/图片/TXT），提取正文并执行交叉质证与时间轴排序。"""
    inputs: List[CrossDocInput] = []
    file_summaries: List[Dict[str, Any]] = []
    for filename, data in file_blobs:
        raw_text, page_count, meta = extract_document_with_metadata(filename, data)
        inputs.append(CrossDocInput(filename=filename, content=raw_text))
        file_summaries.append(
            {
                "filename": filename,
                "page_count": page_count,
                "ocr_used": bool(meta.get("ocr_used")),
                "ocr_confidence": meta.get("ocr_confidence"),
                "char_count": len(raw_text),
            }
        )
    audit_result = audit_cross_documents(inputs, cause_of_action=cause_of_action)
    return audit_result, file_summaries
