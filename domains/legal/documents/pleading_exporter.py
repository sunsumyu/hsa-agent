"""
domains/legal/documents/pleading_exporter.py
============================================
规范法律文书与诉讼文件 (.docx) 确定性生成器：
支持四类正式交付物：
1. complaint（民事起诉状）
2. defense（民事答辩状）
3. demand_letter（商事催告律师函）
4. legal_memo（法律分析工作底稿）
全链路纯标准库 zipfile + OOXML 组装，内嵌确定性诉讼费/保全费测算、4倍 LPR 利率风险提示、
StatuteRegistry 溯源法条依据及合规边界声明，零第三方 python-docx 依赖。
"""

from __future__ import annotations

import io
import zipfile
from datetime import datetime, timezone
from typing import Any, Dict, List, Literal, Optional, Tuple
from xml.sax.saxutils import escape

from pydantic import BaseModel, Field

from domains.legal.gates.legal_calculators import (
    calculate_delay_execution_interest,
    calculate_litigation_fee,
)
from domains.legal.gates.lpr_table import get_lpr_for_date
from domains.legal.registry.law_grounding import (
    COMPLIANCE_DISCLAIMER,
    build_statute_registry_citations,
)

_W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"

_DOC_TITLE_MAP: Dict[str, str] = {
    "complaint": "民 事 起 诉 状",
    "defense": "民 事 答 辩 状",
    "demand_letter": "商 事 催 告 律 师 函",
    "legal_memo": "法 律 分 析 工 作 底 稿",
    "enforcement_application": "民 事 强 制 执 行 申 请 书",
    "preservation_application": "诉 讼 财 产 保 全 申 请 书",
}


class PartyInfo(BaseModel):
    """诉讼当事人或函件主体信息。"""

    name: str
    role: str = ""
    identifier: str = ""
    address: str = ""
    phone: str = ""


class PleadingRequest(BaseModel):
    """规范法律文书生成请求体。"""

    doc_type: Literal[
        "complaint",
        "defense",
        "demand_letter",
        "legal_memo",
        "enforcement_application",
        "preservation_application",
    ] = "complaint"
    cause_of_action: str = "民间借贷纠纷"
    court_name: str = "有管辖权的人民法院"
    title: str = ""
    plaintiff: Optional[PartyInfo] = None
    defendant: Optional[PartyInfo] = None
    claims: List[str] = Field(default_factory=list)
    facts_and_reasons: str = ""
    evidence_list: List[str] = Field(default_factory=list)
    claim_amount: Optional[float] = None
    summary_procedure: bool = False
    annual_rate_pct: Optional[float] = None
    contract_date: Optional[str] = None
    due_date: Optional[str] = None
    citations: List[str] = Field(default_factory=list)
    draft_date: Optional[str] = None


def _plain_disclaimer() -> str:
    return (
        COMPLIANCE_DISCLAIMER.replace("> [!NOTE]\n", "")
        .replace("> ", "")
        .replace("**", "")
        .strip()
    )


def _format_party_lines(default_role: str, party: Optional[PartyInfo]) -> List[str]:
    if party is None:
        return [f"{default_role}：【待补充主体名称/自然人姓名】，证照号码：【待补充】，住所地：【待补充】。"]
    role = party.role.strip() or default_role
    parts = [f"{role}：{party.name}"]
    if party.identifier:
        parts.append(f"证件/信用代码：{party.identifier}")
    if party.address:
        parts.append(f"住所地：{party.address}")
    if party.phone:
        parts.append(f"联系方式：{party.phone}")
    return ["，".join(parts) + "。"]


def _resolve_citations(req: PleadingRequest) -> List[str]:
    if req.citations:
        return [c.strip() for c in req.citations if c.strip()]
    records = build_statute_registry_citations(req.cause_of_action)
    resolved: List[str] = []
    for rec in records[:6]:
        cid = rec.get("citation_id", "")
        snippet = rec.get("snippet", "")
        if cid and snippet:
            resolved.append(f"[CITE:{cid}] {snippet}")
        elif snippet:
            resolved.append(snippet)
    return resolved or [f"《中华人民共和国民法典》关于{req.cause_of_action}的相关规定。"]


def _build_lpr_notice(req: PleadingRequest) -> Optional[str]:
    if req.annual_rate_pct is None:
        return None
    lpr, lpr_eff_date = get_lpr_for_date(req.contract_date)
    cap_pct = round(lpr * 4.0 * 100.0, 2)
    if req.annual_rate_pct <= cap_pct:
        return None
    return (
        f"【利率上限合规提示】当事人主张年利率 {req.annual_rate_pct:.2f}%，"
        f"已超过合同成立时一年期 LPR（{lpr_eff_date} 期：{lpr * 100:.2f}%）四倍上限（{cap_pct:.2f}%），"
        "超出部分依法不予支持，建议在正式提交前调整诉请口径。"
    )


def _compute_quant_lines(req: PleadingRequest) -> Tuple[List[str], Optional[float], Optional[float]]:
    if req.claim_amount is None or req.claim_amount <= 0:
        return [], None, None
    fee = calculate_litigation_fee(req.claim_amount, summary_procedure=req.summary_procedure)
    lines = [
        f"诉讼标的额：人民币 {req.claim_amount:,.2f} 元",
        f"案件受理费测算：全额 {fee.full_fee} 元，实缴 {fee.payable_fee} 元（依据：{fee.statute_basis}）",
        f"财产保全申请费测算：{fee.preservation_fee} 元（法定封顶 5,000 元）",
    ]
    if req.doc_type == "enforcement_application" and req.due_date and req.draft_date:
        try:
            delay = calculate_delay_execution_interest(req.claim_amount, req.due_date, req.draft_date)
            lines.append(
                f"加倍部分迟延履行债务利息：{delay.delay_interest} 元"
                f"（迟延 {delay.days} 天 × 日万分之1.75，依据：{delay.statute_basis}）"
            )
        except ValueError:
            pass
    return lines, fee.payable_fee, fee.preservation_fee


def _build_body_by_type(req: PleadingRequest, facts: str) -> List[Tuple[str, bool, bool]]:
    paras: List[Tuple[str, bool, bool]] = []
    if req.doc_type == "complaint":
        paras.extend((ln, False, False) for ln in _format_party_lines("原告", req.plaintiff))
        paras.extend((ln, False, False) for ln in _format_party_lines("被告", req.defendant))
        paras.append(("诉讼请求：", True, False))
        claims = req.claims or [
            f"1. 判令被告就{req.cause_of_action}项下义务向原告清偿相应款项或承担违约赔偿责任；",
            "2. 判令本案案件受理费、保全费由被告承担。",
        ]
        paras.extend((c, False, False) for c in claims)
        paras.extend([("事实与理由：", True, False), (facts, False, False)])
    elif req.doc_type == "defense":
        paras.extend((ln, False, False) for ln in _format_party_lines("答辩人", req.defendant or req.plaintiff))
        paras.extend((ln, False, False) for ln in _format_party_lines("被答辩人", req.plaintiff))
        paras.append(("答辩请求：", True, False))
        claims = req.claims or ["1. 请求依法驳回被答辩人缺乏事实及法律依据的全部诉讼请求；", "2. 诉讼费用由被答辩人承担。"]
        paras.extend((c, False, False) for c in claims)
        paras.extend([("事实与答辩理由：", True, False), (facts, False, False)])
        paras.append(("【程序与实体抗辩核查要点】诉讼时效届满情况、主体适格性与出资加速到期条件、利率四倍 LPR 上限与格式条款效力。", False, False))
    elif req.doc_type == "enforcement_application":
        paras.extend((ln, False, False) for ln in _format_party_lines("申请执行人", req.plaintiff))
        paras.extend((ln, False, False) for ln in _format_party_lines("被执行人", req.defendant))
        paras.append(("申请执行事项：", True, False))
        claims = req.claims or [
            f"1. 请求依法强制被执行人清偿生效法律文书确定的{req.cause_of_action}款项，并依据《中华人民共和国民事诉讼法》第二百六十条按日万分之一点七五加倍支付迟延履行期间债务利息；",
            "2. 请求通过最高法“总对总”网络查控系统查封、冻结被执行人名下银行存款、网络资金及不动产，并对被执行人采取限制消费令等信用惩戒措施。",
        ]
        paras.extend((c, False, False) for c in claims)
        paras.extend([("事实与执行依据：", True, False), (facts, False, False)])
        paras.append(("【二年申请执行期间核验】依据《中华人民共和国民事诉讼法》第二百四十六条，请核对法律文书规定履行期间届满次日起两年申请执行期间及中断事由。", False, False))
    elif req.doc_type == "preservation_application":
        paras.extend((ln, False, False) for ln in _format_party_lines("申请人", req.plaintiff))
        paras.extend((ln, False, False) for ln in _format_party_lines("被申请人", req.defendant))
        amt_txt = f"{req.claim_amount:,.2f} 元" if req.claim_amount else "相应"
        paras.append(("请求事项：", True, False))
        claims = req.claims or [f"请求依法查封、扣押或冻结被申请人名下价值人民币 {amt_txt} 的银行存款或等值其他财产。"]
        paras.extend((c, False, False) for c in claims)
        paras.append(("担保情况说明：", True, False))
        paras.append(("申请人依据《中华人民共和国民事诉讼法》第一百零三条规定，提交诉讼财产保全责任保险保函或等值财产作为保全担保。", False, False))
        paras.extend([("事实与理由：", True, False), (facts, False, False)])
    elif req.doc_type == "demand_letter":
        paras.extend((ln, False, False) for ln in _format_party_lines("致函对象", req.defendant))
        paras.extend((ln, False, False) for ln in _format_party_lines("委托人", req.plaintiff))
        paras.extend([("一、涉案事项与基本事实：", True, False), (facts, False, False)])
        paras.append(("二、律师郑重催告事项：", True, False))
        claims = req.claims or ["请贵方自收到本催告函之日起七日内足额履行对应付款或补正义务，并与委托人书面确认清偿安排。"]
        paras.extend((c, False, False) for c in claims)
        paras.append(("三、逾期法律后果提示：逾期未履行的，委托人将依法提起诉讼及财产保全；裁判生效后未履行的，将依据《民事诉讼法》第二百六十条加倍计算迟延履行期间债务利息（日万分之一点七五）。", False, False))
    else:
        paras.extend([("一、核心结论与案由定位：", True, False), (f"本工作底稿围绕【{req.cause_of_action}】展开三段论要件核验与风险拆解。", False, False)])
        paras.extend([("二、案件事实与争议焦点：", True, False), (facts, False, False)])
    return paras


def _build_paragraphs(req: PleadingRequest, title: str, citations: List[str], quant_lines: List[str]) -> List[Tuple[str, bool, bool]]:
    """返回 (文本, 是否加粗, 是否居中) 段落列表。"""
    draft_date = req.draft_date or datetime.now(timezone.utc).strftime("%Y年%m月%d日")
    lpr_notice = _build_lpr_notice(req)
    facts = (req.facts_and_reasons or "").strip() or f"围绕{req.cause_of_action}之合同订立、履行及违约/侵权事实详述。"
    evidence = req.evidence_list or ["1. 合同协议/借据等书面凭证", "2. 银行转账回单/支付流水", "3. 书面催告或沟通记录"]

    paras: List[Tuple[str, bool, bool]] = [(title, True, True), (f"案由：{req.cause_of_action}", True, False)]
    paras.extend(_build_body_by_type(req, facts))

    if lpr_notice:
        paras.append((lpr_notice, True, False))
    if quant_lines:
        paras.append(("法定诉讼费用与定量测算明细：", True, False))
        paras.extend((ln, False, False) for ln in quant_lines)

    paras.append(("证据清单：" if req.doc_type != "defense" else "反证与质证清单：", True, False))
    paras.extend((ev, False, False) for ev in evidence)
    paras.append(("援引法条与溯源台账：", True, False))
    paras.extend((ct, False, False) for ct in citations)

    signer_map = {
        "complaint": ("具状人：", True),
        "defense": ("答辩人：", False),
        "enforcement_application": ("申请执行人：", True),
        "preservation_application": ("申请人：", True),
    }
    if req.doc_type in signer_map:
        signer, use_plaintiff = signer_map[req.doc_type]
        party = req.plaintiff if use_plaintiff else req.defendant
        name = party.name if party else "________"
        paras.extend([("此致", False, False), (req.court_name, False, False), (f"{signer}{name}", False, False)])
    paras.extend([(f"日期：{draft_date}", False, False), (_plain_disclaimer(), False, False)])
    return paras


def _para_xml(text: str, *, bold: bool = False, center: bool = False) -> str:
    jc = '<w:jc w:val="center"/>' if center else ""
    ppr = f"<w:pPr>{jc}<w:spacing w:after=\"120\" w:line=\"360\" w:lineRule=\"auto\"/></w:pPr>"
    rpr = "<w:rPr><w:b/></w:rPr>" if bold else ""
    return f"<w:p>{ppr}<w:r>{rpr}<w:t xml:space=\"preserve\">{escape(text)}</w:t></w:r></w:p>"


def package_ooxml_paragraphs(paragraphs: List[Tuple[str, bool, bool]]) -> bytes:
    """将 (文本, 加粗, 居中) 段落列表封装为纯标准库有效 .docx 二进制字节流。"""
    doc_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<w:document xmlns:w="{_W_NS}"><w:body>'
        + "".join(_para_xml(txt, bold=b, center=c) for txt, b, c in paragraphs)
        + "<w:sectPr/></w:body></w:document>"
    )
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
        '<Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>'
        "</Types>"
    )
    root_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
        "</Relationships>"
    )
    doc_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
        "</Relationships>"
    )
    styles_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<w:styles xmlns:w="{_W_NS}">'
        '<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/></w:style>'
        "</w:styles>"
    )

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types)
        zf.writestr("_rels/.rels", root_rels)
        zf.writestr("word/_rels/document.xml.rels", doc_rels)
        zf.writestr("word/styles.xml", styles_xml)
        zf.writestr("word/document.xml", doc_xml)
    return buf.getvalue()


def build_pleading_docx(req: PleadingRequest) -> Tuple[bytes, Dict[str, Any]]:
    """生成法院实务规范法律文书 (.docx) 二进制字节流及元数据。"""
    title = req.title.strip() or _DOC_TITLE_MAP[req.doc_type]
    citations = _resolve_citations(req)
    quant_lines, payable_fee, pres_fee = _compute_quant_lines(req)
    paragraphs = _build_paragraphs(req, title, citations, quant_lines)

    filename = f"{req.doc_type}_{req.cause_of_action}.docx"
    meta = {
        "doc_type": req.doc_type,
        "title": title,
        "filename": filename,
        "paragraph_count": len(paragraphs),
        "litigation_fee": payable_fee,
        "preservation_fee": pres_fee,
        "citation_count": len(citations),
    }
    return package_ooxml_paragraphs(paragraphs), meta
