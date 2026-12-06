"""
app/multi_agent/policy_reviewer_agent.py
========================================
L2 异构专员之三：独立政策法规与临床合理性盲审复核专员（PolicyReviewerSubagent）。

核心机制：
1. 盲审去偏（Blind Review）：构造审查上下文时刻意剥离前序 SQL 文本与推理草稿，仅提供量化摘要与样本，
   防止裁判模型受上游确认偏见（Confirmation Bias）误导；
2. CoT-First XML 裁决：强制输出 `<analysis>`、`<verdict>`（PASS/REVISE）、`<risk_level>` 与 `<exclusion_criteria>`；
3. 零幻觉引文台账：绑定法规检索工具并解析 `[CITE:<id>]` 到结构化 `citations_ledger`。
"""

from __future__ import annotations

import re
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from langchain_core.messages import BaseMessage, HumanMessage, SystemMessage, ToolMessage
from loguru import logger

from app.core.rag.citation_ledger import (
    build_policy_registry_citations,
    merge_citation_ledgers,
    parse_citations_from_tool_output,
)
from domains.hsa.multi_agent.contracts import ReviewVerdictArtifact, RevisionDirective, SQLAuditArtifact
from domains.hsa.multi_agent.dynamic_supervisor import has_english_draft_leakage
from domains.hsa.reporting.policy_matcher import match_policies
from domains.hsa.skills.federated.law_rag_tools import query_law_database
from domains.hsa.skills.rules.analysis_tools import expand_medical_codes, query_knowledge_base
from domains.hsa.skills.schema.schema_tools import check_audit_governance

_REVIEW_TOOLS = [query_knowledge_base, query_law_database, expand_medical_codes, check_audit_governance]
_STATIC_FALLBACK_REVIEW = "建议结合参保人临床主副诊断病历进一步做适应症实质性复核，排除特殊病种合理用药后锁定违规。"

_REVIEWER_SYSTEM_PROMPT = """你是独立的医保政策法规与临床合理性复核专员 (PolicyReviewer)。
你的职责是打破初筛取证的“确认偏见”，站在客观医学与法定证据标准上对初筛结果进行独立质证：
1. 指出是否存在需要豁免剔除的临床合理适应症（如恶性肿瘤内分泌治疗、急诊抢救等），降低假阳性误报；
2. 若引用 `query_law_database` 或 `query_knowledge_base` 返回的法规或规则，必须标注对应的 `[CITE:<id>]` 编号，严禁凭记忆编造未检索到的条款号；
3. 按先分析后裁决顺序使用以下 XML 标签作答：
<analysis>临床合理性复核结论与法规依据（不超过 200 字）</analysis>
<verdict>PASS 或 REVISE（仅当发现必须通过重跑 SQL 剔除合规样本且能给出明确过滤条件时填 REVISE）</verdict>
<risk_level>高 或 中 或 低</risk_level>
<exclusion_criteria>仅当 verdict 为 REVISE 时填写可执行的 SQL 剔除条件，PASS 时留空</exclusion_criteria>"""


def _resolve_statutory_citations(user_query: str) -> List[str]:
    """Resolve statutory citations from policy_matcher without hardcoding articles."""
    matched = match_policies(user_query)
    if not matched:
        return []
    if isinstance(matched, str):
        return [part.strip() for part in re.split(r"[；;]+", matched) if part.strip()]
    if isinstance(matched, list):
        citations: List[str] = []
        for item in matched:
            val = item.get("citation") or item.get("law") if isinstance(item, dict) else item
            text = str(val or "").strip()
            if text:
                citations.append(text)
        return citations
    return []


def _infer_risk_level(text: str, total_amt: float, total_rows: int) -> str:
    """结合 LLM 文本显式标注与确定性金额/条数阈值推断风险等级（高/中/低）。"""
    explicit = re.search(r"风险等级[：:\s]*【?\s*(高|中|低)", text or "")
    if explicit:
        return explicit.group(1)
    if total_amt >= 3000.0 or total_rows >= 50:
        return "高"
    if total_rows == 0:
        return "低"
    return "中"


def _harvest_review_citations(
    tool_calls: Sequence[Any],
    tool_msgs: Sequence[ToolMessage],
    citations: List[str],
) -> List[Dict[str, Any]]:
    """Harvest structured citations from review tool outputs and static policy registry."""
    id_to_name: Dict[str, str] = {}
    for idx, tc in enumerate(tool_calls):
        is_dict = isinstance(tc, dict)
        name = tc.get("name", "") if is_dict else getattr(tc, "name", "")
        tc_id = (tc.get("id") if is_dict else getattr(tc, "id", None)) or f"call_{idx}"
        id_to_name[str(tc_id)] = str(name or "")

    ledger: List[Dict[str, Any]] = []
    for msg in tool_msgs:
        tool_name = id_to_name.get(str(msg.tool_call_id), "")
        parsed = parse_citations_from_tool_output(tool_name, str(msg.content))
        if parsed:
            ledger = merge_citation_ledgers(ledger, [rec.model_dump(mode="json") for rec in parsed])

    registry_records = build_policy_registry_citations("; ".join(citations))
    if registry_records:
        ledger = merge_citation_ledgers(ledger, [rec.model_dump(mode="json") for rec in registry_records])
    return ledger


async def _execute_review_tools(
    tool_calls: Sequence[Any],
    tools: Optional[Sequence[Any]] = None,
) -> List[ToolMessage]:
    """执行 PolicyReviewer 发起的法规库/知识库/医学编码扩展工具调用并返回 ToolMessage 列表。"""
    tool_map = {getattr(t, "name", ""): t for t in (tools or _REVIEW_TOOLS)}
    messages: List[ToolMessage] = []
    for idx, tc in enumerate(tool_calls):
        is_dict = isinstance(tc, dict)
        name = tc.get("name", "") if is_dict else getattr(tc, "name", "")
        args = (tc.get("args") if is_dict else getattr(tc, "args", None)) or {}
        tc_id = (tc.get("id") if is_dict else getattr(tc, "id", None)) or f"call_{idx}"
        tool = tool_map.get(name)
        if tool is None:
            messages.append(ToolMessage(content=f"Unknown tool: {name}", tool_call_id=str(tc_id)))
            continue
        try:
            res = await tool.ainvoke(args)
            messages.append(ToolMessage(content=str(res), tool_call_id=str(tc_id)))
        except Exception as exc:
            messages.append(ToolMessage(content=f"Tool error ({name}): {exc}", tool_call_id=str(tc_id)))
    return messages


def _extract_xml_tag(text: str, tag: str) -> str:
    match = re.search(rf"<{tag}>\s*(.*?)\s*</{tag}>", text or "", re.DOTALL | re.IGNORECASE)
    return match.group(1).strip() if match else ""


def _parse_review_xml(
    raw_text: str,
    total_amt: float,
    total_rows: int,
    allow_revision: bool,
) -> Tuple[str, str, str, Optional[RevisionDirective]]:
    """Parse CoT-First XML verdict and enforce executable revision guardrails."""
    cleaned = (raw_text or "").strip()
    if not cleaned or has_english_draft_leakage(cleaned):
        return _STATIC_FALLBACK_REVIEW, "PASS", _infer_risk_level("", total_amt, total_rows), None

    analysis = _extract_xml_tag(cleaned, "analysis") or cleaned
    raw_verdict = _extract_xml_tag(cleaned, "verdict").upper()
    raw_risk = _extract_xml_tag(cleaned, "risk_level")
    risk = raw_risk if raw_risk in ("高", "中", "低") else _infer_risk_level(cleaned, total_amt, total_rows)
    criteria = _extract_xml_tag(cleaned, "exclusion_criteria")

    if allow_revision and raw_verdict == "REVISE" and len(criteria) >= 4 and total_rows > 0:
        directive = RevisionDirective(exclusion_criteria=criteria, reason=analysis[:120])
        return analysis, "REVISE", risk, directive
    return analysis, "PASS", risk, None


class PolicyReviewerSubagent:
    """剥离前序 SQL 推导过程、独立执行临床豁免降噪与法规对标的复核智能体。"""

    def __init__(self, llm_caller: Optional[Callable[..., Any]] = None):
        """初始化复核专员，支持注入自定义 LLM 调用器以便测试隔离。"""
        self._llm_caller = llm_caller

    def build_blind_review_messages(
        self,
        user_query: str,
        sql_artifacts: List[SQLAuditArtifact],
        citations: List[str],
        revision_round: int = 0,
        allow_revision: bool = True,
    ) -> List[BaseMessage]:
        """构造盲审消息链：隐藏上游 SQL 代码，仅呈现各维度检出笔数、金额、前 200 字符样本与候选法规。"""
        digest_lines = [
            f"- 专项 [{a.focus_title}]: 检出 {a.row_count} 条记录，涉及金额 ¥{a.total_amount:,.2f}，样本摘要: {a.raw_data[:200]}"
            for a in sql_artifacts
        ]
        citation_text = "; ".join(citations) if citations else "请参考 domains/hsa/configs/policy_registry.yaml"
        round_note = "" if (allow_revision and revision_round == 0) else (
            f"\n【复核轮次】：第 {revision_round + 1} 轮（终审确认，仅输出 PASS 与最终风险等级）。"
        )
        user_brief = (
            f"【原始审计命题】：{user_query}\n"
            f"【客观取证摘要（已隐去前序推导过程）】：\n" + "\n".join(digest_lines) + "\n"
            f"【候选法规基准】：{citation_text}{round_note}"
        )
        return [SystemMessage(content=_REVIEWER_SYSTEM_PROMPT), HumanMessage(content=user_brief)]

    async def _call_llm(self, messages: List[BaseMessage], config: Any, allow_tools: bool = True) -> Any:
        """调用 `auditor` 角色模型；初审允许调用法规/术语工具，工具回填二轮终审禁用工具直接下裁决。"""
        if self._llm_caller is not None:
            chat_fn = self._llm_caller
        else:
            from app.core.llm_provider import llm_provider
            chat_fn = llm_provider.chat

        kwargs: Dict[str, Any] = {"role": "auditor", "messages": messages, "config": config, "max_tokens": 1024}
        if allow_tools:
            kwargs["tools"] = _REVIEW_TOOLS
        return await chat_fn(**kwargs)

    async def review(
        self,
        user_query: str,
        sql_artifacts: List[SQLAuditArtifact],
        config: Any = None,
        revision_round: int = 0,
        allow_revision: bool = True,
    ) -> ReviewVerdictArtifact:
        """执行临床合理性与法规对标复核：法规初筛 -> 盲审推理/工具检索 -> XML 裁决解析 -> 引文台账收割。"""
        citations = _resolve_statutory_citations(user_query)
        total_rows = sum(a.row_count for a in sql_artifacts)
        total_amt = sum(a.total_amount for a in sql_artifacts)
        messages = self.build_blind_review_messages(
            user_query, sql_artifacts, citations, revision_round=revision_round, allow_revision=allow_revision
        )

        raw_text = ""
        tool_calls: Sequence[Any] = []
        tool_msgs: List[ToolMessage] = []
        try:
            resp = await self._call_llm(messages, config, allow_tools=True)
            tool_calls = getattr(resp, "tool_calls", None) or []
            if tool_calls:
                tool_msgs = await _execute_review_tools(tool_calls)
                resp = await self._call_llm([*messages, resp, *tool_msgs], config, allow_tools=False)
            raw_text = str(getattr(resp, "content", "") or "").strip()
        except Exception as exc:
            logger.warning(f"[PolicyReviewer] LLM 复核降级为静态法规匹配: {exc}")

        review_text, verdict, risk, directive = _parse_review_xml(
            raw_text, total_amt, total_rows, allow_revision=allow_revision
        )
        citation_note = "; ".join(citations) if citations else "请参考 domains/hsa/configs/policy_registry.yaml"
        citations_ledger = _harvest_review_citations(tool_calls, tool_msgs, citations)
        return ReviewVerdictArtifact(
            exemption_notes=review_text,
            statutory_citations=citations,
            citations_ledger=citations_ledger,
            risk_level=risk,
            adjusted_summary=f"{review_text}\n适用法规依据：{citation_note}",
            verdict=verdict,
            revision_directive=directive,
            revision_round=revision_round,
        )
