"""
domains/legal/documents/redline_exporter.py
===========================================
合同审查红线规则引擎与原生 Word 修订批注 (.docx Track Changes + Comments) 导出器。
使用标准库 zipfile + OOXML 生成，无需第三方 python-docx 依赖，确保在生产环境中零缺失运行。
"""

from __future__ import annotations

import io
import re
import zipfile
from datetime import datetime, timezone
from typing import List, Literal, Optional, Tuple
from xml.sax.saxutils import escape

from pydantic import BaseModel

from domains.legal.agents.fact_extractor import extract_case_metrics
from domains.legal.gates.guarantee_evaluator import GuaranteeEvaluator
from domains.legal.gates.jurisdiction_evaluator import JurisdictionEvaluator
from domains.legal.gates.usury_evaluator import UsuryEvaluator

_W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"


class RedlineEdit(BaseModel):
    """单条合同修订与批注建议。"""

    clause_ref: str
    risk_level: Literal["高危", "中危", "优化"]
    original_text: str = ""
    suggested_text: str
    comment: str
    statute_basis: str


def _find_matching_line(contract_text: str, keywords: Tuple[str, ...]) -> str:
    for line in (contract_text or "").splitlines():
        cleaned = line.strip()
        if cleaned and any(kw in cleaned for kw in keywords):
            return cleaned
    return ""


def analyze_contract_redlines(contract_text: str, *, apply_playbook: bool = True) -> List[RedlineEdit]:
    """对合同文本执行确定性五大高危红线及机构 Playbook 审校检查，生成结构化修订建议。"""
    raw = (contract_text or "").strip()
    edits: List[RedlineEdit] = []

    # 1. 高利与超额违约金红线 (4倍 LPR)
    metrics = extract_case_metrics(raw)
    annual_pct = metrics.get("annual_interest_rate_pct")
    if annual_pct is None:
        pct_m = re.search(r"(\d+(?:\.\d+)?)%", raw)
        if pct_m:
            annual_pct = float(pct_m.group(1))
    if annual_pct is not None:
        fee_pct = float(metrics.get("disguised_fee_rate_pct") or 0.0)
        res = UsuryEvaluator().evaluate(
            float(annual_pct) / 100.0,
            lpr_benchmark=None,
            principal=float(metrics.get("principal_cny") or 100000.0),
            contract_date=metrics.get("contract_date"),
            disguised_fees_rate=fee_pct / 100.0,
        )
        if res.is_usurious:
            orig_line = _find_matching_line(raw, ("利率", "利息", "违约金", "服务费", "%"))
            edits.append(
                RedlineEdit(
                    clause_ref="利率与违约金条款",
                    risk_level="高危",
                    original_text=orig_line,
                    suggested_text="借款利息及逾期违约金合计不超过合同成立时全国银行间同业拆借中心公布的一年期LPR的四倍。",
                    comment=res.clamping_notice or "约定利率超过法定4倍LPR上限，超额部分法院不予支持。",
                    statute_basis="《最高人民法院关于审理民间借贷案件适用法律若干问题的规定》第二十五条",
                )
            )

    # 2. 单方解除与霸王免责/押金不退条款
    unilateral_kws = ("单方解除", "随时解除", "不得退还", "一概不退", "概不退还", "概不负责")
    if any(kw in raw for kw in unilateral_kws):
        orig_line = _find_matching_line(raw, unilateral_kws)
        edits.append(
            RedlineEdit(
                clause_ref="解除权与免责格式条款",
                risk_level="高危",
                original_text=orig_line,
                suggested_text="任何一方违约经书面催告后十日内仍未补正的，守约方有权解除合同；押金及已付款项经核算实际直接损失后多退少补。",
                comment="不合理免除自身责任或限制对方主要权利的格式条款依法无效，且没收全额押金面临法院调减。",
                statute_basis="《中华人民共和国民法典》第四百九十七条、第五百八十五条",
            )
        )

    # 3. 管辖权缺失检查
    if not any(kw in raw for kw in ("管辖", "法院", "仲裁")):
        edits.append(
            RedlineEdit(
                clause_ref="争议解决与管辖条款（增补）",
                risk_level="高危",
                original_text="",
                suggested_text="第X条 争议解决：因本合同引起的或与本合同有关的任何争议，双方应协商解决；协商不成的，依法向守约方住所地有管辖权的人民法院提起诉讼。",
                comment="合同缺失管辖法院约定，违约后可能被迫赴被告住所地异地诉讼，显著增加维权成本。",
                statute_basis="《中华人民共和国民事诉讼法》第三十五条",
            )
        )

    # 4. 交付验收异议期缺失检查
    if not any(kw in raw for kw in ("交付", "交货", "验收", "异议期")):
        edits.append(
            RedlineEdit(
                clause_ref="交付与验收异议条款（增补）",
                risk_level="中危",
                original_text="",
                suggested_text="第X条 交付与验收：收受方应于标的物交付之日起7日内完成检验并出具书面签收单；逾期未提出书面质量异议的，视为数量及外观质量符合约定。",
                comment="缺少明确交付签收与质量异议期约定，易在履行后引发质量和交付争议。",
                statute_basis="《中华人民共和国民法典》第六百二十条",
            )
        )

    # 5. 送达地址确认条款缺失检查
    if not any(kw in raw for kw in ("送达地址", "有效送达", "电子送达")):
        edits.append(
            RedlineEdit(
                clause_ref="司法送达地址确认条款（增补）",
                risk_level="优化",
                original_text="",
                suggested_text="第X条 有效送达：双方确认合同首部载明的邮寄地址及电子邮箱/微信号为履行通知及法院诉讼文书的法定送达地址，邮件妥投或拒收均视为有效送达。",
                comment="补充约定送达地址确认条款，可有效防止诉讼阶段对方失联导致公告送达拖延审期。",
                statute_basis="《最高人民法院关于进一步加强民事送达工作的若干意见》",
            )
        )

    # 6. 无效仲裁协议（或裁或诉 / 机构不明）红线
    if "仲裁" in raw:
        jur = JurisdictionEvaluator().evaluate(cause_of_action="买卖合同纠纷", clause_text=raw)
        if any(f in jur.risk_flags for f in ("INVALID_EITHER_ARBITRATION_OR_LITIGATION", "AMBIGUOUS_ARBITRATION_INSTITUTION")):
            edits.append(
                RedlineEdit(
                    clause_ref="争议解决与仲裁效力红线",
                    risk_level="高危",
                    original_text=_find_matching_line(raw, ("仲裁", "起诉", "法院")),
                    suggested_text="因本合同引起的或与本合同有关的任何争议，均提交北京仲裁委员会按其现行有效仲裁规则仲裁解决，仲裁裁决是终局的。",
                    comment="检出‘或裁或诉’并列约定或仲裁机构名称不明确，依据司法解释该仲裁协议自始无效。",
                    statute_basis="；".join(jur.statute_basis),
                )
            )

    # 7. 保证方式不明、保证期间不明与公司对外担保决议红线
    if any(kw in raw for kw in ("担保", "保证人", "连带保证", "一般保证", "保证责任")):
        is_corp = any(k in raw for k in ("公司担保", "公司提供担保", "公司为", "有限公司", "丙公司", "乙公司"))
        is_rel = any(k in raw for k in ("控股股东", "实际控制人", "关联担保", "为股东"))
        gua = GuaranteeEvaluator().evaluate(
            guarantee_clause=raw,
            is_corporate_guarantor=is_corp,
            is_related_party_guarantee=is_rel,
            has_shareholder_resolution=("股东会决议" in raw),
            has_board_resolution=("董事会决议" in raw),
        )
        if (
            gua.corporate_guarantee_valid is False
            or "UNCLEAR_GUARANTEE_PERIOD_DEFAULT_6M" in gua.risk_flags
            or "DEFAULT_GENERAL_GUARANTEE_PRESUMPTION" in gua.risk_flags
        ):
            edits.append(
                RedlineEdit(
                    clause_ref="担保方式、保证期间与公司决议条款",
                    risk_level="高危",
                    original_text=_find_matching_line(raw, ("担保", "保证")),
                    suggested_text="保证人自愿承担连带责任保证，保证期间为主债务履行期届满之日起二年；保证人为公司的，签约时须同步交付经适格股东会或董事会审议通过的有效担保决议原件。",
                    comment=gua.summary,
                    statute_basis="；".join(gua.statute_basis),
                )
            )

    if apply_playbook:
        from domains.legal.registry.playbook_registry import playbook_registry

        existing_refs = {e.clause_ref for e in edits}
        for hit in playbook_registry.evaluate_contract(raw):
            if hit["clause_ref"] in existing_refs:
                continue
            edits.append(
                RedlineEdit(
                    clause_ref=hit["clause_ref"],
                    risk_level=hit["risk_level"],
                    original_text=hit["original_text"],
                    suggested_text=hit["suggested_text"],
                    comment=hit["comment"],
                    statute_basis=hit["statute_basis"],
                )
            )
            existing_refs.add(hit["clause_ref"])

    return edits


def _build_comments_xml(edits: List[RedlineEdit], author: str, timestamp: str) -> str:
    items: List[str] = []
    for idx, edit in enumerate(edits, 1):
        full_comment = f"[{edit.risk_level} | {edit.clause_ref}] {edit.comment}（依据：{edit.statute_basis}）"
        items.append(
            f'<w:comment w:id="{idx}" w:author="{escape(author)}" w:date="{timestamp}" w:initials="AL">'
            f'<w:p><w:r><w:t xml:space="preserve">{escape(full_comment)}</w:t></w:r></w:p>'
            f"</w:comment>"
        )
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<w:comments xmlns:w="{_W_NS}">'
        + "".join(items)
        + "</w:comments>"
    )


def _para_xml(text: str, *, bold: bool = False) -> str:
    rpr = "<w:rPr><w:b/></w:rPr>" if bold else ""
    return f'<w:p><w:r>{rpr}<w:t xml:space="preserve">{escape(text)}</w:t></w:r></w:p>'


def _redline_para_xml(
    *,
    comment_id: int,
    orig: str,
    suggested: str,
    author: str,
    timestamp: str,
    rev_id_base: int,
) -> str:
    del_xml = ""
    if orig:
        del_xml = (
            f'<w:del w:id="{rev_id_base}" w:author="{escape(author)}" w:date="{timestamp}">'
            f'<w:r><w:delText xml:space="preserve">{escape(orig)}</w:delText></w:r>'
            "</w:del>"
        )
    ins_xml = (
        f'<w:ins w:id="{rev_id_base + 1}" w:author="{escape(author)}" w:date="{timestamp}">'
        f'<w:r><w:t xml:space="preserve">{escape(suggested)}</w:t></w:r>'
        "</w:ins>"
    )
    return (
        "<w:p>"
        f'<w:commentRangeStart w:id="{comment_id}"/>'
        f"{del_xml}{ins_xml}"
        f'<w:commentRangeEnd w:id="{comment_id}"/>'
        f'<w:r><w:commentReference w:id="{comment_id}"/></w:r>'
        "</w:p>"
    )


def _build_document_xml(
    title: str,
    contract_text: str,
    edits: List[RedlineEdit],
    author: str,
    timestamp: str,
) -> str:
    body_parts: List[str] = [
        _para_xml(f"Argus Legal AI 合同智能审查修订稿 — {title}", bold=True),
        _para_xml(f"风险审校摘要：共识别 {len(edits)} 项修订/批注建议（含原生 Word 修订追踪与右侧批注）。"),
    ]

    # 建立原文行 -> 修订映射
    matched_indices = set()
    line_to_edit: dict[int, tuple[int, RedlineEdit]] = {}
    lines = [ln.strip() for ln in (contract_text or "").splitlines() if ln.strip()]
    for edit_idx, edit in enumerate(edits, 1):
        if not edit.original_text:
            continue
        for line_idx, ln in enumerate(lines):
            if line_idx not in line_to_edit and (edit.original_text in ln or ln in edit.original_text):
                line_to_edit[line_idx] = (edit_idx, edit)
                matched_indices.add(edit_idx)
                break

    rev_counter = 100
    for line_idx, ln in enumerate(lines):
        if line_idx in line_to_edit:
            cid, edit = line_to_edit[line_idx]
            body_parts.append(
                _redline_para_xml(
                    comment_id=cid,
                    orig=ln,
                    suggested=edit.suggested_text,
                    author=author,
                    timestamp=timestamp,
                    rev_id_base=rev_counter,
                )
            )
            rev_counter += 2
        else:
            body_parts.append(_para_xml(ln))

    # 追加未匹配原文或缺失条款增补项
    unmatched = [(idx, ed) for idx, ed in enumerate(edits, 1) if idx not in matched_indices]
    if unmatched:
        body_parts.append(_para_xml("【增补及重点修订条款建议】", bold=True))
        for cid, edit in unmatched:
            body_parts.append(
                _redline_para_xml(
                    comment_id=cid,
                    orig=edit.original_text,
                    suggested=edit.suggested_text,
                    author=author,
                    timestamp=timestamp,
                    rev_id_base=rev_counter,
                )
            )
            rev_counter += 2

    body_parts.append(
        _para_xml("合规边界提示：本修订稿由智能体辅助生成，正式签约前请由持证律师结合具体交易背景复核。")
    )
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<w:document xmlns:w="{_W_NS}">'
        "<w:body>"
        + "".join(body_parts)
        + "<w:sectPr/></w:body></w:document>"
    )


def build_redline_docx(
    title: str,
    contract_text: str,
    edits: Optional[List[RedlineEdit]] = None,
    *,
    author: str = "Argus Legal AI",
) -> bytes:
    """生成带 Word 原生 Track Changes (<w:del>/<w:ins>) 与批注 (comments.xml) 的 .docx 字节流。"""
    resolved_edits = edits if edits is not None else analyze_contract_redlines(contract_text)
    timestamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
        '<Override PartName="/word/comments.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.comments+xml"/>'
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
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/comments" Target="comments.xml"/>'
        '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
        "</Relationships>"
    )
    styles_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<w:styles xmlns:w="{_W_NS}">'
        '<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/></w:style>'
        "</w:styles>"
    )

    document_xml = _build_document_xml(title, contract_text, resolved_edits, author, timestamp)
    comments_xml = _build_comments_xml(resolved_edits, author, timestamp)

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types)
        zf.writestr("_rels/.rels", root_rels)
        zf.writestr("word/_rels/document.xml.rels", doc_rels)
        zf.writestr("word/styles.xml", styles_xml)
        zf.writestr("word/document.xml", document_xml)
        zf.writestr("word/comments.xml", comments_xml)
    return buf.getvalue()
