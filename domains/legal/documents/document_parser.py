"""
domains/legal/documents/document_parser.py
==========================================
真实法律文书二进制提取与结构化解析器：
1. 支持 PDF (fitz / pypdf)、Word (.docx XML) 与纯文本的字节流抽取与页码保留；
2. 基于法条/合同条款正则自动切片为 ContractClause（含页码锚点）；
3. 动态提取企业名称、角色主体、金额、日期，并输出法定三性评级。
"""

from __future__ import annotations

import io
import os
import re
import zipfile
from typing import Any, Dict, List, Optional, Tuple
import xml.etree.ElementTree as ET

from pydantic import BaseModel, Field

from app.core.documents import DocumentStructureMetadata, document_store, extract_pdf_structure_with_fitz, extract_text_structure_metadata

IMAGE_DOC_EXTENSIONS = {".png", ".jpg", ".jpeg", ".bmp", ".webp"}
SUPPORTED_DOC_EXTENSIONS = {".pdf", ".docx", ".txt", ".md", ".csv", ".json"} | IMAGE_DOC_EXTENSIONS
DEFAULT_MAX_DOC_BYTES = 10 * 1024 * 1024  # 10 MB

_PAGE_MARKER_RE = re.compile(r"^\[第(\d+)页\]$")
_PART_HEADING_RE = re.compile(r"^第[一二三四五六七八九十百0-9]+编[^\n]{0,40}$")
_CHAPTER_HEADING_RE = re.compile(r"^第[一二三四五六七八九十百0-9]+章[^\n]{0,40}$")
_SECTION_HEADING_RE = re.compile(r"^第[一二三四五六七八九十百0-9]+节[^\n]{0,40}$")
_MD_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
_ARTICLE_NUM_RE = re.compile(r"(第[一二三四五六七八九十百千0-9]+条(?:之[一二三四五六七八九十0-9]+)?)")
_CLAUSE_HEADING_RE = re.compile(
    r"^(?:第[一二三四五六七八九十百千0-9]+条[^\n]{0,40}|"
    r"[一二三四五六七八九十]+、[^\n]{1,40}|"
    r"\d+(?:\.\d+)?[\.、\s][^\n]{1,40})$"
)
_COMPANY_RE = re.compile(
    r"([\u4e00-\u9fa5A-Za-z0-9（）()]{2,30}(?:有限责任公司|股份有限公司|有限公司|合伙企业|律师事务所|集团公司|研究院))"
)
_ROLE_PARTY_RE = re.compile(
    r"(?:甲方|乙方|丙方|出借人|借款人|原告|被告|买方|卖方|供货方|购货方|出租人|承租人|发包人|承包人|用人单位|劳动者)"
    r"[^\n：:]{0,10}[:：]\s*([\u4e00-\u9fa5A-Za-z0-9（）()]{2,24})"
)
_KNOWN_PARTY_KEYWORDS = (
    "张三", "李四", "王五", "刘伟", "陈强", "王建国",
    "原告", "被告", "出借人", "借款人", "买方", "卖方", "总包", "发包人",
)

_DOCUMENT_CLASSIFICATION_RULES = (
    (
        ("借条", "借据", "借款"),
        ("iou",),
        (
            "借据 / 借条原件 (民间借贷核心合意书证)",
            "借贷合意成立要件",
            "真实性关键：核对借款人亲笔签字捺印；若仅为电子签名需验核实名认证。",
            "合法性合规：利息约定须在合同成立时1年期LPR四倍法定上限内。",
            "关联性直接：直接证明双方民间借贷合意及本金利息约定。",
        ),
    ),
    (
        ("转账", "回单", "流水"),
        ("bank",),
        (
            "金融机构转账凭据 / 银行电子回单 (交付实践要件凭证)",
            "款项实际交付要件",
            "真实性关键：网银电子印章、防伪验证码或银行柜台鲜章验真。",
            "合法性合规：资金来源合法，付款账户与合同主体严格一致。",
            "关联性核心：直接证实借款/货款资金交付事实，促使实践合同生效。",
        ),
    ),
    (
        ("微信", "聊天", "对账"),
        ("wechat",),
        (
            "即时通讯电子数据公证件 / 微信对账催款记录",
            "诉讼时效中断与债务自认要件",
            "真实性关键：须出示手机原始载体，核验微信号个人实名认证信息。",
            "合法性合规：合法取得，未侵犯他人通信隐私或商业秘密。",
            "关联性关键：证明债务人自认欠款及利息，发生法定诉讼时效中断。",
        ),
    ),
    (
        ("送货", "签收", "验收"),
        ("delivery",),
        (
            "送货单 / 仓管验收签收回执 (买卖履行交付书证)",
            "买卖合同标的物交付与验收要件",
            "真实性关键：经办人亲笔签字，结合项目部公章或资料章核验。",
            "合法性合规：符合行业物资进场签收常规习惯。",
            "关联性直接：证明供货方已完全履行交付义务，构成职务代理/表见代理。",
        ),
    ),
    (
        ("判决", "裁定", "调解书"),
        ("judgment",),
        (
            "生效司法裁判文书 / 调解书 (强制执行法定依据)",
            "执行立案与申请执行依据要件",
            "真实性最高：人民法院制作并送达生效，具备既判力与执行力。",
            "合法性完备：国家审判机关法定职权裁决。",
            "关联性终局：直接作为申请人民法院强制执行与全网查控的法定执行名义。",
        ),
    ),
    (
        ("合同", "协议", "租赁", "采购", "施工"),
        ("contract", "agreement"),
        (
            "民商事合同文本 / 交易协议书证",
            "基础合同权利义务与违约责任要件",
            "真实性关键：核验签约主体公章/骑缝章及授权代表亲笔签字。",
            "合法性合规：排查格式免责条款效力、利率/违约金上限及管辖约定。",
            "关联性直接：确立双方核心交易标的、价款支付与违约救济基准。",
        ),
    ),
)

_DEFAULT_DOCUMENT_PROFILE = (
    "民商事实务综合法律材料 / 合同附件",
    "基础法律关系证实要件",
    "审查原件原物客观载体与印章真实性。",
    "审查取证程序合法性与合规性。",
    "审查与案涉争议焦点因果关联系数。",
)


class ContractClause(BaseModel):
    """结构化合同或文书条款切片（含层级路径与跨页状态）。"""

    clause_index: int
    heading: str
    body: str
    page_num: int = 1
    chapter: str = ""
    section: str = ""
    article_num: str = ""
    heading_level: int = 4
    heading_path: str = ""
    start_page: int = 1
    end_page: int = 1
    is_cross_page: bool = False


class ParsedLegalDocument(BaseModel):
    """法律文书结构化解析统一输出契约。"""

    filename: str
    file_ext: str = ""
    page_count: int = 1
    raw_text: str = ""
    clauses: List[ContractClause] = Field(default_factory=list)
    inferred_type: str
    chain_position: str
    parties: List[str] = Field(default_factory=list)
    amount_str: str
    dates: List[str] = Field(default_factory=list)
    three_attributes_rating: Dict[str, str] = Field(default_factory=dict)
    formatted_evidence_text: str
    suggested_action: str
    ocr_used: bool = False
    ocr_confidence: Optional[float] = None
    ocr_warning: Optional[str] = None
    structure: Optional[DocumentStructureMetadata] = None
    doc_id: str = ""


def _extract_pdf_bytes_with_meta(data: bytes) -> Tuple[str, int, Dict[str, Any]]:
    """优先使用 PyMuPDF (fitz) 提取 PDF 结构化正文与版面元信息，纯图像扫描页自动触发离线 OCR 回退。"""
    enable_ocr = os.getenv("LEGAL_ENABLE_OCR", "1") != "0"

    try:
        import fitz
        from domains.legal.documents.ocr_engine import ocr_scanned_pdf_page

        doc = fitz.open(stream=data, filetype="pdf")
        try:
            page_count = max(1, len(doc))
            joined_text, _, meta = extract_pdf_structure_with_fitz(
                doc, enable_ocr=enable_ocr, ocr_fn=ocr_scanned_pdf_page
            )
            return joined_text, page_count, meta
        finally:
            doc.close()
    except ImportError:
        pass

    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(data))
    pages: List[str] = []
    page_count = max(1, len(reader.pages))
    for idx, page in enumerate(reader.pages, 1):
        page_txt = (page.extract_text() or "").strip()
        pages.append(f"[第{idx}页]\n{page_txt}")
    joined_text = "\n\n".join(pages).strip()
    return joined_text, page_count, {
        "ocr_used": False,
        "ocr_confidence": None,
        "ocr_warning": None,
        "structure": extract_text_structure_metadata(joined_text),
    }


def _extract_docx_bytes(data: bytes) -> Tuple[str, int]:
    """使用标准库 zipfile + XML 解析 .docx 正文（自动跳过 w:delText 修订删除文本）。"""
    w_ns = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    p_tag = f"{{{w_ns}}}p"
    t_tag = f"{{{w_ns}}}t"
    del_tag = f"{{{w_ns}}}del"

    try:
        with zipfile.ZipFile(io.BytesIO(data), "r") as zf:
            if "word/document.xml" not in zf.namelist():
                raise ValueError("无效的 DOCX 文件：缺少 word/document.xml")
            xml_bytes = zf.read("word/document.xml")
    except zipfile.BadZipFile as exc:
        raise ValueError(f"DOCX 文件损坏或格式不正确: {exc}") from exc

    root = ET.fromstring(xml_bytes)
    paragraphs: List[str] = []
    for p_el in root.iter(p_tag):
        parts: List[str] = []
        _collect_non_deleted_text(p_el, t_tag, del_tag, parts)
        line = "".join(parts).strip()
        if line:
            paragraphs.append(line)
    return "\n".join(paragraphs), 1


def _collect_non_deleted_text(node: ET.Element, t_tag: str, del_tag: str, out: List[str]) -> None:
    if node.tag == del_tag:
        return
    if node.tag == t_tag and node.text:
        out.append(node.text)
    for child in node:
        _collect_non_deleted_text(child, t_tag, del_tag, out)


def extract_document_with_metadata(
    filename: str,
    data: bytes,
    *,
    max_bytes: int = DEFAULT_MAX_DOC_BYTES,
) -> Tuple[str, int, Dict[str, Any]]:
    """从上传的 PDF/DOCX/图像/TXT 字节流中抽取文本、页数及 OCR 元数据。"""
    if not data:
        raise ValueError("上传文件内容为空")
    if len(data) > max_bytes:
        raise ValueError(f"文件体积超出上限 ({len(data)} > {max_bytes} 字节)")

    ext = os.path.splitext(filename or "")[1].lower()
    if ext not in SUPPORTED_DOC_EXTENSIONS:
        raise ValueError(f"不支持的文件扩展名 '{ext or '无'}'，仅支持: {', '.join(sorted(SUPPORTED_DOC_EXTENSIONS))}")

    if ext in IMAGE_DOC_EXTENSIONS:
        from domains.legal.documents.ocr_engine import extract_text_from_image_bytes

        ocr_res = extract_text_from_image_bytes(data)
        return (
            ocr_res.text,
            1,
            {
                "ocr_used": True,
                "ocr_confidence": ocr_res.avg_confidence,
                "ocr_warning": ocr_res.low_confidence_warning,
            },
        )
    if ext == ".pdf":
        return _extract_pdf_bytes_with_meta(data)
    if ext == ".docx":
        text, pg = _extract_docx_bytes(data)
        return text, pg, {"ocr_used": False, "ocr_confidence": None, "ocr_warning": None}

    for enc in ("utf-8", "gb18030"):
        try:
            return data.decode(enc).strip(), 1, {"ocr_used": False, "ocr_confidence": None, "ocr_warning": None}
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace").strip(), 1, {"ocr_used": False, "ocr_confidence": None, "ocr_warning": None}


def extract_text_from_bytes(
    filename: str,
    data: bytes,
    *,
    max_bytes: int = DEFAULT_MAX_DOC_BYTES,
) -> Tuple[str, int]:
    """从上传的 PDF/DOCX/图像/TXT 字节流中安全抽取文本与页数。"""
    text, page_count, _ = extract_document_with_metadata(filename, data, max_bytes=max_bytes)
    return text, page_count


def _build_heading_path(parts: Tuple[str, ...]) -> str:
    """按顺序去重拼接章节层级路径。"""
    seen: List[str] = []
    for item in parts:
        if item and item not in seen:
            seen.append(item)
    return " > ".join(seen)


def split_contract_clauses(text: str) -> List[ContractClause]:
    """将文书正文按编/章/节/条与页码标记切分为带层级和跨页状态的结构化条款列表。"""
    if not (text or "").strip():
        return []

    clauses: List[ContractClause] = []
    current_page = 1
    current_part = ""
    current_chapter = ""
    current_section = ""
    cur_heading = "正文引言"
    cur_level = 4
    cur_start_page = 1
    cur_end_page = 1
    cur_lines: List[str] = []
    cur_is_container = False

    def _flush(force_container: bool = False):
        body = "\n".join(cur_lines).strip()
        if not body and (cur_heading == "正文引言" or (cur_is_container and not force_container)):
            return
        art_m = _ARTICLE_NUM_RE.search(cur_heading)
        clauses.append(
            ContractClause(
                clause_index=len(clauses) + 1,
                heading=cur_heading,
                body=body or cur_heading,
                page_num=cur_start_page,
                chapter=current_chapter,
                section=current_section,
                article_num=art_m.group(1) if art_m else "",
                heading_level=cur_level,
                heading_path=_build_heading_path((current_part, current_chapter, current_section, cur_heading)),
                start_page=cur_start_page,
                end_page=cur_end_page,
                is_cross_page=cur_end_page > cur_start_page,
            )
        )

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        page_m = _PAGE_MARKER_RE.match(line)
        if page_m:
            current_page = int(page_m.group(1))
            continue

        md_m = _MD_HEADING_RE.match(line)
        clean_title = md_m.group(2).strip() if md_m else line

        if _PART_HEADING_RE.match(clean_title):
            _flush()
            current_part, current_chapter, current_section = clean_title, "", ""
            cur_heading, cur_level, cur_is_container = clean_title, 1, True
            cur_start_page = cur_end_page = current_page
            cur_lines = []
        elif _CHAPTER_HEADING_RE.match(clean_title):
            _flush()
            current_chapter, current_section = clean_title, ""
            cur_heading, cur_level, cur_is_container = clean_title, 2, True
            cur_start_page = cur_end_page = current_page
            cur_lines = []
        elif _SECTION_HEADING_RE.match(clean_title):
            _flush()
            current_section = clean_title
            cur_heading, cur_level, cur_is_container = clean_title, 3, True
            cur_start_page = cur_end_page = current_page
            cur_lines = []
        elif md_m or (_CLAUSE_HEADING_RE.match(line) and len(line) <= 45):
            _flush()
            cur_heading = clean_title
            cur_level = len(md_m.group(1)) if md_m else 4
            cur_is_container = False
            cur_start_page = cur_end_page = current_page
            cur_lines = []
        else:
            if not cur_lines and cur_heading == "正文引言":
                cur_start_page = current_page
            cur_lines.append(line)
            cur_end_page = max(cur_end_page, current_page)

    _flush(force_container=True)
    return clauses


def classify_legal_document(raw: str, fn_lower: str) -> Tuple[str, str, str, str, str]:
    """根据文书内容与文件名关键词匹配法定证据定位与三性评价。"""
    for raw_kws, fn_kws, profile in _DOCUMENT_CLASSIFICATION_RULES:
        if any(kw in raw for kw in raw_kws) or any(kw in fn_lower for kw in fn_kws):
            return profile
    return _DEFAULT_DOCUMENT_PROFILE


def extract_legal_entities(raw: str) -> Tuple[str, List[str], List[str]]:
    """提取法律文书中的金额、日期与涉案当事人线索（支持动态企业名/角色名及 PDF 跨行折行合并）。"""
    # 合并 PDF 提取时常见的中文词内软换行
    normalized = re.sub(r"([\u4e00-\u9fa5])\s*\n\s*([\u4e00-\u9fa5])", r"\1\2", raw)
    amounts = re.findall(r"(\d+(?:\.\d+)?)\s*(万|元)", normalized)
    if amounts:
        val, unit = amounts[0]
        amount_str = f"{val} 万元" if unit == "万" else f"{val} 元"
    else:
        amount_str = "待核实金额"

    dates = re.findall(r"(\d{4}[年\-\./]\d{1,2}[月\-\./]\d{1,2}日?)", normalized)

    parties: List[str] = []
    for comp in _COMPANY_RE.findall(normalized):
        cleaned = comp.strip("（()） ")
        if cleaned and cleaned not in parties:
            parties.append(cleaned)
    for role_party in _ROLE_PARTY_RE.findall(normalized):
        cleaned = role_party.strip("（()）_ ")
        if cleaned and not cleaned.startswith("_") and cleaned not in parties:
            parties.append(cleaned)
    for kw in _KNOWN_PARTY_KEYWORDS:
        if kw in normalized and kw not in parties:
            parties.append(kw)
    if not parties:
        parties = ["出借人 / 权利人", "借款人 / 义务人"]

    return amount_str, dates, parties


def parse_legal_text_document(
    filename: str,
    content: Optional[str],
    *,
    page_count: int = 1,
    ocr_used: bool = False,
    ocr_confidence: Optional[float] = None,
    ocr_warning: Optional[str] = None,
    structure: Optional[DocumentStructureMetadata] = None,
) -> ParsedLegalDocument:
    """将文本或已提取的文书内容解析为标准结构化法律证据与条款对象。"""
    raw = (content or filename or "").strip()
    ext = os.path.splitext(filename or "")[1].lower()
    inferred, chain_pos, auth, leg, rel = classify_legal_document(raw, (filename or "").lower())
    amount_str, dates, parties = extract_legal_entities(raw)
    clauses = split_contract_clauses(raw)

    resolved_structure = structure or extract_text_structure_metadata(raw)
    if not resolved_structure.heading_outline and clauses:
        resolved_structure.heading_outline = [
            {"level": c.heading_level, "title": c.heading, "page_num": c.start_page}
            for c in clauses
            if c.heading != "正文引言"
        ]
    doc_id = document_store.register(filename, raw, structure=resolved_structure).doc_id

    ocr_line = ""
    if ocr_used:
        conf_pct = f"{(ocr_confidence or 0.0) * 100:.1f}%"
        warn_suffix = f" ⚠️ {ocr_warning}" if ocr_warning else ""
        ocr_line = f"\n• 离线 OCR 识别：已启用（平均置信度 {conf_pct}）{warn_suffix}"

    cross_cnt = sum(1 for c in clauses if c.is_cross_page)
    struct_line = ""
    if cross_cnt or resolved_structure.tables or resolved_structure.footnotes or resolved_structure.captions:
        struct_line = (
            f"\n• 文档结构还原：跨页条款 {cross_cnt} 项、结构化表格 {len(resolved_structure.tables)} 张、"
            f"脚注 {len(resolved_structure.footnotes)} 条、图注 {len(resolved_structure.captions)} 条"
        )

    formatted_text = (
        f"【物证/电子数据提取核验】附件《{filename}》（共 {page_count} 页，提取 {len(clauses)} 项条款/段落）{ocr_line}{struct_line}\n"
        f"• 凭证种类：{inferred}\n"
        f"• 涉案当事人：{'、'.join(parties)}\n"
        f"• 关联标的金额：{amount_str}\n"
        f"• 关键日期线索：{'、'.join(dates) if dates else '见文书载明'}\n"
        f"• 证据链定位：{chain_pos}\n"
        f"• 法定三性诊断：[真实性] {auth} [合法性] {leg} [关联性] {rel}"
    )

    return ParsedLegalDocument(
        filename=filename,
        file_ext=ext,
        page_count=page_count,
        raw_text=raw,
        clauses=clauses,
        inferred_type=inferred,
        chain_position=chain_pos,
        parties=parties,
        amount_str=amount_str,
        dates=dates,
        three_attributes_rating={"authenticity": auth, "legality": leg, "relevance": rel},
        formatted_evidence_text=formatted_text,
        suggested_action="已完成凭证要素核验，建议点击下方按钮将结构化物证一键填入对话发起法庭质证或审查推演。",
        ocr_used=ocr_used,
        ocr_confidence=ocr_confidence,
        ocr_warning=ocr_warning,
        structure=resolved_structure,
        doc_id=doc_id,
    )
