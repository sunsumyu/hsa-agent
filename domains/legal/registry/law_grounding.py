"""
domains/legal/registry/law_grounding.py
=========================================
法律领域法源检索与引文账本核验深模块：
1. 将静态案由法条注册表 (StatuteRegistry) 转为标准化 CitationRecord 账本底座；
2. 异步检索 1819 部国家法律法规 RAG 服务 (query_law_database)，并解析 [CITE:xxx] 溯源锚点；
3. 对 LLM 输出中的 [CITE:xxx] 进行真伪校验，自动附注法源引文溯源账本与合规边界免责提示。
"""

from __future__ import annotations

import asyncio
import os
import re
from typing import Any, Dict, List, Optional, Tuple

from loguru import logger
from pydantic import BaseModel, Field

from app.core.rag.citation_ledger import (
    CitationRecord,
    make_citation_id,
    make_content_hash,
    merge_citation_ledgers,
    parse_citations_from_tool_output,
)
from domains.legal.registry.statute_registry import statute_registry
from domains.legal.registry.temporal_guard import check_temporal_statute_validity

_CITE_ID_RE = re.compile(r"\[CITE:([a-z0-9_]+)\]")

COMPLIANCE_DISCLAIMER = (
    "> [!NOTE]\n"
    "> **合规边界提示**：本分析基于所提供材料与法源知识库辅助生成，仅供参考，"
    "不构成执业律师正式法律意见或法院裁判承诺。重大诉讼或签约决策请由持证律师复核。"
)


class LegalCitationAudit(BaseModel):
    """法律报告引文与时空效力核验结果。"""

    verified_ids: List[str] = Field(default_factory=list)
    unverified_ids: List[str] = Field(default_factory=list)
    abolished_citations: List[str] = Field(default_factory=list)
    needs_retroactivity_notice: bool = False
    total_ledger_count: int = 0
    has_unverified: bool = False


def build_statute_registry_citations(cause: str) -> List[Dict[str, Any]]:
    """将 StatuteRegistry 中对应案由的法定依据转为标准溯源账本记录。"""
    schema = statute_registry.get_cause_of_action(cause)
    if not schema or not schema.governing_laws:
        return []

    records: List[Dict[str, Any]] = []
    for law in schema.governing_laws:
        snippet = f"《{law.name}》{law.article}：{law.title}"
        cid = make_citation_id("policy_registry", law.name, law.article, snippet)
        rec = CitationRecord(
            citation_id=cid,
            source_type="policy_registry",
            source_doc=f"domains/legal/registry/statutes/{law.code}",
            section_path=law.article,
            law_title=law.name,
            article_num=law.article,
            snippet=snippet[:300],
            content_hash=make_content_hash(snippet),
        )
        records.append(rec.model_dump())
    return records


def _format_grounded_context(ledger: List[Dict[str, Any]]) -> str:
    """将法源溯源账本格式化为供 Prompt 注入的精炼条文上下文。"""
    if not ledger:
        return ""
    lines = ["【已核验法源条文检索（引用时请尽量标注对应 [CITE:xxx] 编号）】："]
    for idx, item in enumerate(ledger[:8], 1):
        cid = item.get("citation_id", "")
        law_title = item.get("law_title") or item.get("source_doc", "相关法规")
        article_num = item.get("article_num", "")
        snippet = str(item.get("snippet", "")).replace("\n", " ").strip()[:220]
        title_str = f"《{law_title}》{article_num}".strip()
        lines.append(f"{idx}. [CITE:{cid}] {title_str}：{snippet}")
    return "\n".join(lines)


async def retrieve_grounded_statutes(
    cause: str,
    query_text: str,
    *,
    top_k: int = 4,
) -> Tuple[str, List[Dict[str, Any]]]:
    """联合 StatuteRegistry 与外部法规 RAG 服务检索权威法源并返回 (Prompt上下文, 溯源账本)。"""
    baseline_ledger = build_statute_registry_citations(cause)
    rag_ledger: List[Dict[str, Any]] = []

    if os.getenv("LEGAL_ENABLE_LAW_RAG", "1") != "0":
        rag_timeout = float(os.getenv("LEGAL_LAW_RAG_TIMEOUT", "3.0"))
        search_query = f"{cause} {(query_text or '').strip()[:120]}".strip()
        try:
            from domains.hsa.skills.federated.law_rag_tools import query_law_database

            raw_report = await asyncio.wait_for(
                query_law_database.ainvoke({"query": search_query, "top_k": top_k, "prefer_local": True}),
                timeout=rag_timeout,
            )
            parsed = parse_citations_from_tool_output("query_law_database", str(raw_report or ""))
            rag_ledger = [rec.model_dump() for rec in parsed]
        except Exception as exc:
            logger.debug(f"[LawGrounding] 外部法规 RAG 检索跳过或超时，使用本地法条注册表: {exc}")

    merged_ledger = merge_citation_ledgers(baseline_ledger, rag_ledger)
    prompt_context = _format_grounded_context(merged_ledger)
    return prompt_context, merged_ledger


def audit_and_append_citations(
    report_text: str,
    ledger: List[Dict[str, Any]],
    *,
    append_disclaimer: bool = True,
    contract_date: Optional[str] = None,
) -> Tuple[str, LegalCitationAudit]:
    """校验报告正文中的 [CITE:xxx] 锚点与法源时空效力，并追加溯源账本与合规边界提示。"""
    text = (report_text or "").rstrip()
    known_ids = {
        str(item["citation_id"])
        for item in (ledger or [])
        if isinstance(item, dict) and item.get("citation_id")
    }

    cited_in_text: List[str] = []
    for m in _CITE_ID_RE.finditer(text):
        cid = m.group(1)
        if cid not in cited_in_text:
            cited_in_text.append(cid)

    verified = [cid for cid in cited_in_text if cid in known_ids]
    unverified = [cid for cid in cited_in_text if cid not in known_ids]
    temporal_res = check_temporal_statute_validity(text, contract_date=contract_date)
    abolished_names = [h.statute_name for h in temporal_res.abolished_hits]

    audit = LegalCitationAudit(
        verified_ids=verified,
        unverified_ids=unverified,
        abolished_citations=abolished_names,
        needs_retroactivity_notice=temporal_res.needs_retroactivity_notice,
        total_ledger_count=len(known_ids),
        has_unverified=len(unverified) > 0,
    )

    sections: List[str] = [text] if text else []
    if unverified:
        sections.append(
            "\n> [!WARNING]\n"
            f"> **法源引文核验告警**：检测到未经法源库账本确认的引用锚点 "
            f"`{', '.join(unverified)}`，请人工复核条文原文与现行效力。"
        )

    if temporal_res.abolished_hits and "已废止法源引用告警" not in text:
        hit_lines = "；".join(
            f"{h.statute_name}（已于 {h.abolished_date} 废止，应改引 {h.replacement}）"
            for h in temporal_res.abolished_hits
        )
        sections.append(
            "\n> [!WARNING]\n"
            f"> **已废止法源引用告警**：检测到文本引用了已失效旧法：{hit_lines}。"
        )

    if temporal_res.needs_retroactivity_notice and temporal_res.retroactivity_notice and "跨民法典时间效力提示" not in text:
        sections.append(
            "\n> [!NOTE]\n"
            f"> **跨民法典时间效力提示**：{temporal_res.retroactivity_notice}"
        )

    if ledger and "法源引文溯源账本" not in text:
        ledger_lines = ["\n### 📚 法源引文溯源账本"]
        for item in ledger[:8]:
            cid = item.get("citation_id", "")
            law_title = item.get("law_title") or "相关法规"
            article_num = item.get("article_num") or ""
            source_doc = item.get("source_doc", "")
            chash = item.get("content_hash", "")
            title_display = f"《{law_title}》{article_num}".strip()
            ledger_lines.append(
                f"- `[CITE:{cid}]` {title_display} — `{source_doc}` | 哈希: `{chash}`"
            )
        sections.append("\n".join(ledger_lines))

    if append_disclaimer and "合规边界提示" not in text:
        sections.append("\n" + COMPLIANCE_DISCLAIMER)

    return "\n".join(sections), audit
