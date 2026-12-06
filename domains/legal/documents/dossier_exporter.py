"""
domains/legal/documents/dossier_exporter.py
===========================================
全案诉讼风险与证据综合工作册 (.docx) 统一导出器：
汇总管辖/仲裁门禁、保证责任与公司越权门禁、诉讼费与4倍LPR红线测算、多文档交叉矛盾及证据时间轴，
生成面向出庭代理词撰写与合伙人复核的一站式 Word (.docx) 工作册。
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from pydantic import BaseModel, Field

from domains.legal.documents.cross_doc_auditor import CrossDocInput, audit_cross_documents
from domains.legal.documents.pleading_exporter import (
    _build_lpr_notice,
    _compute_quant_lines,
    _plain_disclaimer,
    _resolve_citations,
    PleadingRequest,
    package_ooxml_paragraphs,
)
from domains.legal.gates.guarantee_evaluator import GuaranteeEvaluator
from domains.legal.gates.jurisdiction_evaluator import JurisdictionEvaluator


class CaseDossierRequest(BaseModel):
    """全案诉讼综合工作册导出请求体。"""

    title: str = "全案诉讼风险与证据综合工作册"
    cause_of_action: str = "民间借贷纠纷"
    facts_summary: str = ""
    claim_amount: Optional[float] = None
    summary_procedure: bool = False
    cross_province: bool = False
    jurisdiction_clause: str = ""
    annual_rate_pct: Optional[float] = None
    contract_date: Optional[str] = None
    guarantee_clause: str = ""
    principal_due_date: Optional[str] = None
    claim_date: Optional[str] = None
    sued_principal_within_period: bool = False
    is_corporate_guarantor: bool = False
    is_related_party_guarantee: bool = False
    has_shareholder_resolution: bool = False
    has_board_resolution: bool = False
    is_wholly_owned_subsidiary: bool = False
    documents: List[CrossDocInput] = Field(default_factory=list)


def build_case_dossier_docx(req: CaseDossierRequest) -> Tuple[bytes, Dict[str, Any]]:
    """串联管辖、担保、定量精算、跨文档质证与引文账本，打包生成全案工作册 .docx。"""
    jur = JurisdictionEvaluator().evaluate(
        cause_of_action=req.cause_of_action,
        clause_text=req.jurisdiction_clause,
        claim_amount=req.claim_amount,
        cross_province=req.cross_province,
    )
    paras: List[Tuple[str, bool, bool]] = [
        (req.title, True, True),
        (f"涉案案由：{req.cause_of_action} | 生成时间：{datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}", False, False),
        ("一、案情摘要", True, False),
        ((req.facts_summary or "").strip() or "按提交凭证与程序设定执行全案要素核查。", False, False),
        ("二、主管与管辖权审查结论", True, False),
        (jur.summary, False, False),
        (f"推荐受案机构：{jur.recommended_venue}（审级：{jur.court_level}）", False, False),
    ]
    if jur.statute_basis:
        paras.append((f"管辖依据：{'；'.join(jur.statute_basis)}", False, False))

    if any([req.guarantee_clause.strip(), req.is_corporate_guarantor, req.is_related_party_guarantee, req.is_wholly_owned_subsidiary]):
        gua = GuaranteeEvaluator().evaluate(
            guarantee_clause=req.guarantee_clause,
            principal_due_date=req.principal_due_date,
            claim_date=req.claim_date,
            sued_principal_within_period=req.sued_principal_within_period,
            is_corporate_guarantor=req.is_corporate_guarantor,
            is_related_party_guarantee=req.is_related_party_guarantee,
            has_shareholder_resolution=req.has_shareholder_resolution,
            has_board_resolution=req.has_board_resolution,
            is_wholly_owned_subsidiary=req.is_wholly_owned_subsidiary,
        )
        paras.append(("三、保证责任与公司决议审查", True, False))
        paras.append((gua.summary, False, False))
        if gua.risk_flags:
            paras.append((f"担保风险标识：{', '.join(gua.risk_flags)}", False, False))

    pleading_proxy = PleadingRequest(
        cause_of_action=req.cause_of_action,
        claim_amount=req.claim_amount,
        summary_procedure=req.summary_procedure,
        annual_rate_pct=req.annual_rate_pct,
        contract_date=req.contract_date,
    )
    quant_lines, payable_fee, pres_fee = _compute_quant_lines(pleading_proxy)
    lpr_notice = _build_lpr_notice(pleading_proxy)
    if quant_lines or lpr_notice:
        paras.append(("四、司法定量测算与利率合规校验", True, False))
        paras.extend((ln, False, False) for ln in quant_lines)
        if lpr_notice:
            paras.append((lpr_notice, True, False))

    conflict_count = 0
    timeline_count = 0
    if req.documents:
        audit = audit_cross_documents(req.documents, cause_of_action=req.cause_of_action)
        conflict_count = len(audit.conflicts)
        timeline_count = len(audit.timeline)
        paras.append(("五、多文档交叉质证与证据时间轴", True, False))
        paras.append((audit.risk_summary, False, False))
        for c in audit.conflicts:
            paras.append((f"[{c.severity} | {c.conflict_type}] {c.summary}（依据：{c.statute_basis}）", False, False))
        for ev in audit.timeline:
            flag = " [时序倒挂异常]" if ev.is_anomaly else ""
            paras.append((f"- {ev.date} | {ev.filename} | {ev.event_summary}{flag}", False, False))

    citations = _resolve_citations(pleading_proxy)
    paras.append(("六、核验法条溯源台账与合规边界", True, False))
    paras.extend((ct, False, False) for ct in citations)
    paras.append((_plain_disclaimer(), False, False))

    meta = {
        "title": req.title,
        "filename": f"case_dossier_{req.cause_of_action}.docx",
        "forum": jur.forum,
        "court_level": jur.court_level,
        "litigation_fee": payable_fee,
        "preservation_fee": pres_fee,
        "conflict_count": conflict_count,
        "timeline_count": timeline_count,
    }
    return package_ooxml_paragraphs(paras), meta
