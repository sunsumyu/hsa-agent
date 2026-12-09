# Zero-Hallucination Document Traceability & Citation Guardrail Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Upgrade Argus's RAG ingestion, retrieval tools, `L1`/`L2` evidence pipelines, and deterministic report renderer with a System 2 Citation Guardrail so every policy/legal citation in final audit reports is cryptographically traceable to the current turn's retrieved vector/law chunks or registered policy YAML, achieving 0% fabricated citations.

**Architecture:** Introduce a deterministic `CitationRecord` ledger (`app/core/rag/citation_ledger.py`) stored append-only per turn in `AuditState.retrieved_citations`. Retrieval layers (`rag_fusion_ranker.py`, `law_rag_tools.py`) stamp stable `[CITE:<id>]` anchors and SHA-256 content hashes onto every chunk. Both `L1` (`ToolEvidenceExtractor`) and `L2` (`PolicyReviewerSubagent` + `MultiAgentHubOrchestrator`) harvest these records into `AuditState`. Before rendering, `citation_guardrail.py` expands valid `[CITE:<id>]` tokens from the ledger, strips fabricated IDs, and intercepts any ungrounded free-text `《...》第X条` citations, while `traceability_section_builder.py` renders a verifiable Chapter 6 Citation Provenance Table.

**Tech Stack:** Python 3.11+, Pydantic V2, LangGraph, LangChain Core, Pytest (`pytest-asyncio`), `hashlib` (SHA-256).

## Global Constraints

- Never break any of the 1,323 existing unit tests or SSE streaming contracts (`REPORTER` remains sole `MESSAGE` emitter).
- Strictly follow `docs/ARCHITECTURE_REFACTORING_GUIDE.md` 10-second Gate Checklist: every new/modified function `<= 50` lines, zero `# 1. / # 2.` step comments, zero `state.pop()` or in-place `state[k] = v` mutation, zero raw SQL substring checks, zero hardcoded statutory articles in Python guardrail code.
- Windows PowerShell 5.1 shell: never use `&&`; use `;` and run tests with `python -m pytest ...`.
- Strict TDD per task: write failing test first (verify RED), write minimal implementation (verify GREEN), run covering regressions, commit cleanly.
- Follow `AGENTS.md`: never write ad-hoc debug scripts in `scratch/` or `scripts/`.

---

## File Structure Map

- **Create:** `app/core/rag/citation_ledger.py` — `CitationRecord` Pydantic model, deterministic `make_citation_id`, content hash helper, structured `[CITE:<id>]` parser (`parse_citations_from_tool_output`), policy-string ledger builder (`build_policy_registry_citations`), and deduplicating merge reducer (`merge_citation_ledgers`).
- **Modify:** `app/core/state.py` & `app/core/state_governance.py` — Add `retrieved_citations` to `TaskArtifacts` with `_merge_citations` reducer, initialize in `build_initial_audit_state`, and reset to `[]` in `create_turn_reset_patch`.
- **Modify:** `scripts/chunk_and_ingest_corpus.py` — Enrich chunk metadata with `doc_id`, `source`, `chunk_index`, `heading_path`, `law_title`, `article_num`, and `content_hash`.
- **Modify:** `app/core/rag/rag_fusion_ranker.py` — Stamp `[CITE:rag_<8hex>]` and `[哈希: <12hex>]` in `render_rag_report`.
- **Modify:** `app/skills/federated/law_rag_tools.py` — Stamp `[CITE:law_<8hex>]` and `哈希: <12hex>` in `_render_law_report` (text and table results).
- **Modify:** `app/core/tool_engine/tool_evidence_extractor.py` & `app/agents/coder_agent.py` — Harvest `retrieved_citations` from RAG/Law tool calls into `ProcessedToolResults` and emit into `AuditState` when non-empty.
- **Modify:** `app/multi_agent/contracts.py`, `app/multi_agent/policy_reviewer_agent.py`, `app/multi_agent/hub_orchestrator.py` — Harvest RAG/Law + policy-registry `CitationRecord`s in `L2` and emit `retrieved_citations` into `AuditState`.
- **Create:** `app/core/guardrails/citation_guardrail.py` — System 2 deterministic `[CITE:<id>]` expander, fabricated-ID stripper, free-text `《法规》第X条` verifier/blocker, and `CitationGuardResult` contract.
- **Modify:** `app/reporting/traceability_section_builder.py`, `app/reporting/report_renderer.py`, `app/reporting/reporter_node_orchestrator.py` — Enforce `enforce_citation_grounding` before rendering, label Chapter 1 origin (`[向量库实查]` vs `[静态规则兜底]`), and render Chapter 6 Citation Provenance Table.

---

### Task 1: Citation Provenance Contracts, Deterministic Ledger & State Lifecycle

**Files:**
- Create: `app/core/rag/citation_ledger.py`
- Modify: `app/core/state.py:45-95`
- Modify: `app/core/state_governance.py:55-107`
- Test: `tests/unit/rag/test_citation_ledger.py`

**Interfaces:**
- Consumes: `app/core/state.py`, `app/core/state_governance.py`
- Produces: `CitationRecord`, `make_citation_id`, `make_content_hash`, `extract_law_and_article`, `parse_citations_from_tool_output`, `build_policy_registry_citations`, `merge_citation_ledgers`; `AuditState["retrieved_citations"]`

- [ ] **Step 1: Write the failing test**

```python
# tests/unit/rag/test_citation_ledger.py
from app.core.rag.citation_ledger import (
    CitationRecord,
    build_policy_registry_citations,
    make_citation_id,
    merge_citation_ledgers,
    parse_citations_from_tool_output,
)
from app.core.state_governance import build_initial_audit_state, create_turn_reset_patch


def test_make_citation_id_is_deterministic_and_prefixed():
    cid1 = make_citation_id("law_rag", "行政法规/条例.pdf", "第12页", "第十五条内容")
    cid2 = make_citation_id("law_rag", "行政法规/条例.pdf", "第12页", "第十五条内容")
    assert cid1 == cid2
    assert cid1.startswith("law_")
    assert len(cid1) == 12


def test_parse_citations_from_law_and_rag_tool_outputs():
    law_text = (
        "【法规库检索报告 - 「骗保」 Top 1 条命中】\n"
        "1. [CITE:law_11223344] [来源: 行政法规/医疗保障基金使用监督管理条例.pdf | 第5页 | 哈希: aabbccddeeff]\n"
        "   条文: 第十五条 定点医药机构不得分解住院。\n"
    )
    records = parse_citations_from_tool_output("query_law_database", law_text)
    assert len(records) == 1
    rec = records[0]
    assert rec.citation_id == "law_11223344"
    assert rec.source_type == "law_rag"
    assert rec.page_num == 5
    assert rec.article_num == "第十五条"
    assert rec.content_hash == "aabbccddeeff"

    rag_text = (
        "【RAG 专家检索报告 - 基于 1 组查询扩展】\n"
        "1. [CITE:rag_55667788] [来源: official_hsa_regulations_corpus.md] | [层级: 第一编 > 第三章] | [哈希: 112233445566]\n"
        "   内容: 《国家基本医疗保险用药管理暂行办法》第三十八条 严禁倒买倒卖。\n"
    )
    rag_recs = parse_citations_from_tool_output("query_knowledge_base", rag_text)
    assert len(rag_recs) == 1
    assert rag_recs[0].citation_id == "rag_55667788"
    assert rag_recs[0].source_type == "vector_rag"
    assert rag_recs[0].law_title == "国家基本医疗保险用药管理暂行办法"
    assert rag_recs[0].article_num == "第三十八条"


def test_merge_ledger_deduplicates_and_turn_reset_clears_citations():
    r1 = CitationRecord(
        citation_id="law_11223344",
        source_type="law_rag",
        source_doc="条例.pdf",
        snippet="第十五条",
    ).model_dump(mode="json")
    merged = merge_citation_ledgers([r1], [r1])
    assert len(merged) == 1

    init_state = build_initial_audit_state("测试", "sess-1")
    assert init_state["retrieved_citations"] == []

    reset_patch = create_turn_reset_patch({**init_state, "retrieved_citations": [r1]})
    assert reset_patch["retrieved_citations"] == []


def test_build_policy_registry_citations_parses_semicolon_entries():
    recs = build_policy_registry_citations(
        "《医疗保障基金使用监督管理条例》（国务院令第735号）第十五条；《中华人民共和国刑法》第二百六十六条"
    )
    assert len(recs) == 2
    assert recs[0].source_type == "policy_registry"
    assert recs[0].law_title == "医疗保障基金使用监督管理条例"
    assert recs[0].article_num == "第十五条"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/unit/rag/test_citation_ledger.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'app.core.rag.citation_ledger'`

- [ ] **Step 3: Write minimal implementation**

```python
# app/core/rag/citation_ledger.py
from __future__ import annotations

import hashlib
import re
from typing import Any, Dict, List, Literal, Optional, Tuple

from pydantic import BaseModel

SourceType = Literal["vector_rag", "law_rag", "policy_registry"]

_PREFIX_MAP: Dict[str, str] = {
    "law_rag": "law",
    "vector_rag": "rag",
    "policy_registry": "pol",
}

_LAW_BLOCK_RE = re.compile(
    r"\[CITE:(?P<cid>[a-z]+_[a-f0-9]+)\]\s*\[来源:\s*(?P<src>[^|\]]+)"
    r"(?:\s*\|\s*第(?P<page>\d+)页)?"
    r"(?:\s*\|\s*哈希:\s*(?P<chash>[a-f0-9]+))?[^\]]*\]\s*\n\s*(?:条文|表格):\s*(?P<body>.*?)"
    r"(?=\n\d+\.\s*\[CITE:|\n\[表\d+\]|\n（引用|\Z)",
    re.DOTALL,
)

_RAG_BLOCK_RE = re.compile(
    r"\[CITE:(?P<cid>[a-z]+_[a-f0-9]+)\]\s*\[来源:\s*(?P<src>[^\]]+)\]\s*\|\s*\[层级:\s*(?P<path>[^\]]+)\]"
    r"(?:\s*\|\s*\[哈希:\s*(?P<chash>[a-f0-9]+)\])?\s*\n\s*内容:\s*(?P<body>.*?)(?=\n\d+\.\s*\[CITE:|\Z)",
    re.DOTALL,
)

_LAW_TITLE_RE = re.compile(r"《([^》]{2,45})》")
_ARTICLE_NUM_RE = re.compile(r"(第[一二三四五六七八九十百千0-9]+条(?:第[一二三四五六七八九十0-9]+款)?)")


class CitationRecord(BaseModel):
    citation_id: str
    source_type: SourceType
    source_doc: str
    section_path: str = ""
    page_num: Optional[int] = None
    law_title: str = ""
    article_num: str = ""
    snippet: str = ""
    content_hash: str = ""


def make_content_hash(text: str) -> str:
    return hashlib.sha256((text or "").strip().encode("utf-8")).hexdigest()[:12]


def make_citation_id(source_type: SourceType, source_doc: str, locator: str, snippet: str) -> str:
    prefix = _PREFIX_MAP.get(source_type, "ref")
    raw = f"{source_type}|{source_doc.strip()}|{locator.strip()}|{(snippet or '').strip()[:120]}"
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:8]
    return f"{prefix}_{digest}"


def extract_law_and_article(text: str, source_doc: str = "") -> Tuple[str, str]:
    title_match = _LAW_TITLE_RE.search(text or "")
    law_title = title_match.group(1).strip() if title_match else ""
    if not law_title and source_doc:
        base = source_doc.rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
        law_title = re.sub(r"\.(pdf|md|txt|docx?)$", "", base, flags=re.IGNORECASE).strip()
    art_match = _ARTICLE_NUM_RE.search(text or "")
    article_num = art_match.group(1).strip() if art_match else ""
    return law_title, article_num


def _parse_law_blocks(output_text: str) -> List[CitationRecord]:
    records: List[CitationRecord] = []
    for m in _LAW_BLOCK_RE.finditer(output_text):
        src = m.group("src").strip()
        body = m.group("body").strip()
        law_title, article_num = extract_law_and_article(body, src)
        records.append(
            CitationRecord(
                citation_id=m.group("cid"),
                source_type="law_rag",
                source_doc=src,
                page_num=int(m.group("page")) if m.group("page") else None,
                law_title=law_title,
                article_num=article_num,
                snippet=body[:300],
                content_hash=m.group("chash") or make_content_hash(body),
            )
        )
    return records


def _parse_rag_blocks(output_text: str) -> List[CitationRecord]:
    records: List[CitationRecord] = []
    for m in _RAG_BLOCK_RE.finditer(output_text):
        src = m.group("src").strip()
        path = m.group("path").strip()
        body = m.group("body").strip()
        law_title, article_num = extract_law_and_article(f"{path} {body}", src)
        records.append(
            CitationRecord(
                citation_id=m.group("cid"),
                source_type="vector_rag",
                source_doc=src,
                section_path=path,
                law_title=law_title,
                article_num=article_num,
                snippet=body[:300],
                content_hash=m.group("chash") or make_content_hash(body),
            )
        )
    return records


def parse_citations_from_tool_output(tool_name: str, output_text: str) -> List[CitationRecord]:
    """从 RAG / 法规检索工具返回文本中提取结构化溯源记录。"""
    if not output_text or "[CITE:" not in output_text:
        return []
    if tool_name == "query_law_database":
        return _parse_law_blocks(output_text)
    if tool_name in {"query_knowledge_base", "search_expert_knowledge"}:
        return _parse_rag_blocks(output_text)
    return _parse_law_blocks(output_text) or _parse_rag_blocks(output_text)


def build_policy_registry_citations(policy_basis: str) -> List[CitationRecord]:
    """将静态 policy_matcher / policy_registry 条文转为标准溯源记录。"""
    if not policy_basis:
        return []
    records: List[CitationRecord] = []
    for entry in re.split(r"[；;]+", policy_basis):
        text = entry.strip()
        if not text:
            continue
        law_title, article_num = extract_law_and_article(text)
        cid = make_citation_id("policy_registry", law_title or "policy_registry", article_num, text)
        records.append(
            CitationRecord(
                citation_id=cid,
                source_type="policy_registry",
                source_doc="configs/policy_registry.yaml",
                section_path=article_num,
                law_title=law_title,
                article_num=article_num,
                snippet=text[:300],
                content_hash=make_content_hash(text),
            )
        )
    return records


def merge_citation_ledgers(
    left: Optional[List[Dict[str, Any]]],
    right: Optional[List[Dict[str, Any]]],
) -> List[Dict[str, Any]]:
    """按 citation_id 去重的 Append-Only 溯源账本合并器；支持空列表重置。"""
    if right is not None and len(right) == 0 and left:
        return []
    merged: Dict[str, Dict[str, Any]] = {}
    for item in (left or []) + (right or []):
        if isinstance(item, dict) and item.get("citation_id"):
            merged[item["citation_id"]] = item
    return list(merged.values())
```

Update `app/core/state.py`:
- Add reducer `_merge_citations(left: List, right: List) -> List` delegating to `merge_citation_ledgers` from `app.core.rag.citation_ledger`.
- Add `retrieved_citations: Annotated[List[Dict[str, Any]], _merge_citations]` to `TaskArtifacts`.

Update `app/core/state_governance.py`:
- Add `"retrieved_citations": []` to both `build_initial_audit_state` and `create_turn_reset_patch`.

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m pytest tests/unit/rag/test_citation_ledger.py tests/unit/multi_agent/test_global_lifecycle_and_cleanup.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add app/core/rag/citation_ledger.py app/core/state.py app/core/state_governance.py tests/unit/rag/test_citation_ledger.py
git commit -m "feat(rag): add deterministic CitationRecord ledger and turn-isolated AuditState field"
```

---

### Task 2: Ingestion Metadata Enrichment & Retrieval `[CITE:<id>]` Anchoring

**Files:**
- Modify: `scripts/chunk_and_ingest_corpus.py:43-97`
- Modify: `app/core/rag/rag_fusion_ranker.py:225-242`
- Modify: `app/skills/federated/law_rag_tools.py:42-77`
- Test: `tests/unit/rag/test_retrieval_citation_anchoring.py`

**Interfaces:**
- Consumes: `make_citation_id`, `make_content_hash`, `extract_law_and_article`, `parse_citations_from_tool_output`
- Produces: `[CITE:rag_<8hex>]` and `[CITE:law_<8hex>]` stamped retrieval reports round-tripping cleanly through `parse_citations_from_tool_output`

- [ ] **Step 1: Write the failing test**

```python
# tests/unit/rag/test_retrieval_citation_anchoring.py
from types import SimpleNamespace
from app.core.rag.citation_ledger import parse_citations_from_tool_output
from app.core.rag.rag_fusion_ranker import render_rag_report
from app.skills.federated.law_rag_tools import _render_law_report


def test_render_rag_report_stamps_cite_id_and_round_trips():
    hit = SimpleNamespace(
        content="《医疗保障基金使用监督管理条例》第十五条 严禁分解住院。",
        metadata={"source": "official_hsa_regulations_corpus.md", "heading_path": "第一编 > 第三章"},
    )
    report = render_rag_report([hit], expansion_count=2)
    assert "[CITE:rag_" in report
    assert "[哈希:" in report

    parsed = parse_citations_from_tool_output("query_knowledge_base", report)
    assert len(parsed) == 1
    assert parsed[0].source_doc == "official_hsa_regulations_corpus.md"
    assert parsed[0].section_path == "第一编 > 第三章"
    assert parsed[0].article_num == "第十五条"


def test_render_law_report_stamps_cite_id_and_round_trips():
    payload = {
        "text_results": [
            {
                "source": "行政法规/医疗保障基金使用监督管理条例.pdf",
                "page_num": 8,
                "text": "第十九条 参保人员不得利用其享受医疗保障待遇的机会转卖药品。",
            }
        ],
        "table_results": [],
    }
    report = _render_law_report(payload, query="转卖药品", top_k=5)
    assert "[CITE:law_" in report
    assert "哈希:" in report

    parsed = parse_citations_from_tool_output("query_law_database", report)
    assert len(parsed) == 1
    assert parsed[0].page_num == 8
    assert parsed[0].article_num == "第十九条"
    assert parsed[0].law_title == "医疗保障基金使用监督管理条例"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/unit/rag/test_retrieval_citation_anchoring.py -v`
Expected: FAIL (`assert "[CITE:rag_" in report` fails)

- [ ] **Step 3: Write minimal implementation**

Update `render_rag_report` in `app/core/rag/rag_fusion_ranker.py`:
```python
def render_rag_report(sorted_hits: List[Any], expansion_count: int = 1) -> str:
    """将排序后的 RAG 命中项渲染为带确定性 [CITE:<id>] 锚点的结构化报告。"""
    if not sorted_hits:
        return "🔍 [RAG] 未在知识库中找到相关合规性依据。"

    from app.core.rag.citation_ledger import make_citation_id, make_content_hash

    formatted = [f"【RAG 专家检索报告 - 基于 {expansion_count} 组查询扩展】"]
    for i, item in enumerate(sorted_hits, 1):
        metadata = getattr(item, "metadata", {}) or {}
        source = str(metadata.get("source", "Unknown"))
        path = str(metadata.get("heading_path", "ROOT"))
        content = getattr(item, "content", "")
        content_str = content.strip() if isinstance(content, str) else str(content)
        cid = str(metadata.get("citation_id") or make_citation_id("vector_rag", source, path, content_str))
        chash = str(metadata.get("content_hash") or make_content_hash(content_str))
        formatted.append(
            f"{i}. [CITE:{cid}] [来源: {source}] | [层级: {path}] | [哈希: {chash}]\n   内容: {content_str}\n"
        )
    return "\n".join(formatted)
```

Update `_render_law_report` in `app/skills/federated/law_rag_tools.py` so each `text_results` and `table_results` entry computes:
```python
cid = make_citation_id("law_rag", source, str(page or ""), content)
chash = make_content_hash(content)
```
and renders:
```python
f"{i}. [CITE:{cid}] [来源: {source}{page_note} | 哈希: {chash}]\n   条文: {content}\n"
```
(and similarly `[表{j}] [CITE:{cid}] [来源: {source}{page_note} | 表头: {header} | 哈希: {chash}]\n   表格: {text}\n` for `table_results`), while updating the trailing instruction to remind the LLM to cite `[CITE:xxx]` handles alongside regulation names and page numbers.

Update `perform_semantic_chunking` in `scripts/chunk_and_ingest_corpus.py` by extracting a small helper `_build_chunk_record(filepath, chunk_index, part, chapter, title, body_text)` (`<= 25` lines) that enriches each chunk dict with `doc_id`, `source`, `chunk_index`, `heading_path`, `law_title`, `article_num`, `content_hash`, and `char_count`.

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m pytest tests/unit/rag/test_retrieval_citation_anchoring.py tests/unit/test_law_rag_tools.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add app/core/rag/rag_fusion_ranker.py app/skills/federated/law_rag_tools.py scripts/chunk_and_ingest_corpus.py tests/unit/rag/test_retrieval_citation_anchoring.py
git commit -m "feat(rag): stamp deterministic CITE IDs and content hashes in RAG/law reports and chunk metadata"
```

---

### Task 3: Harvest Retrieval Ledger Automatically in `L1` (`ToolEvidenceExtractor`) & `L2` (`PolicyReviewer` + `Hub`)

**Files:**
- Modify: `app/core/tool_engine/tool_evidence_extractor.py:29-188`
- Modify: `app/agents/coder_agent.py:210-225`
- Modify: `app/multi_agent/contracts.py:45-53`
- Modify: `app/multi_agent/policy_reviewer_agent.py:50-139`
- Modify: `app/multi_agent/hub_orchestrator.py:67-105`
- Test: `tests/unit/rag/test_ledger_harvesting_l1_and_l2.py`

**Interfaces:**
- Consumes: `parse_citations_from_tool_output`, `build_policy_registry_citations`, `merge_citation_ledgers`
- Produces: `ProcessedToolResults.retrieved_citations`, `ReviewVerdictArtifact.citations_ledger`, `AuditState["retrieved_citations"]` populated on both `L1` and `L2`

- [ ] **Step 1: Write the failing test**

```python
# tests/unit/rag/test_ledger_harvesting_l1_and_l2.py
import pytest
from langchain_core.messages import AIMessage
from app.core.tool_engine.tool_evidence_extractor import ToolEvidenceExtractor
from app.multi_agent.contracts import SQLAuditArtifact
from app.multi_agent.policy_reviewer_agent import PolicyReviewerSubagent


def test_tool_evidence_extractor_harvests_law_rag_citations():
    law_output = (
        "【法规库检索报告 - 「骗保」 Top 1 条命中】\n"
        "1. [CITE:law_abcdef12] [来源: 行政法规/医疗保障基金使用监督管理条例.pdf | 第6页 | 哈希: 001122334455]\n"
        "   条文: 第十五条 定点医药机构不得分解住院。\n"
    )
    extractor = ToolEvidenceExtractor()
    processed = extractor.process(
        results=[({"id": "tc1", "name": "query_law_database"}, law_output)],
        state={"sql_history": [], "raw_data": "", "retrieved_citations": []},
    )
    assert len(processed.retrieved_citations) == 1
    assert processed.retrieved_citations[0]["citation_id"] == "law_abcdef12"


@pytest.mark.asyncio
async def test_policy_reviewer_populates_citations_ledger_from_tools(monkeypatch):
    class FakeLawTool:
        name = "query_law_database"

        async def ainvoke(self, args):
            return (
                "【法规库检索报告 - 「重复收费」 Top 1 条命中】\n"
                "1. [CITE:law_99887766] [来源: 行政法规/医疗保障基金使用监督管理条例.pdf | 第5页 | 哈希: aabbcc112233]\n"
                "   条文: 第十五条 严禁重复收费。\n"
            )

    monkeypatch.setattr("app.multi_agent.policy_reviewer_agent._REVIEW_TOOLS", [FakeLawTool()])
    calls = 0

    async def fake_llm(role, messages, tools=None, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            return AIMessage(
                content="",
                tool_calls=[{"id": "tc1", "name": "query_law_database", "args": {"query": "重复收费"}}],
            )
        return AIMessage(content="经核查触发 [CITE:law_99887766]，风险等级：高")

    art = SQLAuditArtifact(subtask_id="s1", focus_title="重复收费", row_count=5, total_amount=2000.0, validated=True)
    verdict = await PolicyReviewerSubagent(llm_caller=fake_llm).review("重复收费核查", [art])
    ids = [c["citation_id"] for c in verdict.citations_ledger]
    assert "law_99887766" in ids
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/unit/rag/test_ledger_harvesting_l1_and_l2.py -v`
Expected: FAIL (`AttributeError: 'ProcessedToolResults' object has no attribute 'retrieved_citations'`)

- [ ] **Step 3: Write minimal implementation**

1. In `app/core/tool_engine/tool_evidence_extractor.py`:
   - Import `field` from `dataclasses` and add `retrieved_citations: List[Dict[str, Any]] = field(default_factory=list)` to `ProcessedToolResults`, exposing `"retrieved_citations": self.retrieved_citations` in `to_dict()`.
   - Add module helper `_harvest_citations(results, existing_citations)` calling `parse_citations_from_tool_output(t_call.get("name", ""), str(res))` and `merge_citation_ledgers(...)`.
2. In `app/agents/coder_agent.py`: in the returned state patch (lines 212-224), add `"retrieved_citations": processed["retrieved_citations"]` **only when non-empty** (`if processed.get("retrieved_citations"): patch["retrieved_citations"] = processed["retrieved_citations"]`) so SQL-only steps never trigger the empty-list reset on the turn ledger.
3. In `app/multi_agent/contracts.py`: add `citations_ledger: List[Dict[str, Any]] = Field(default_factory=list)` to `ReviewVerdictArtifact`.
4. In `app/multi_agent/policy_reviewer_agent.py`: harvest `CitationRecord`s from executed `tool_msgs` (matching tool names from `tool_calls`) and merge with `build_policy_registry_citations("; ".join(citations))` into `verdict.citations_ledger`.
5. In `app/multi_agent/hub_orchestrator.py`: when `verdict and verdict.citations_ledger`, include `"retrieved_citations": verdict.citations_ledger` in `execute_hub`'s returned state patch.

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m pytest tests/unit/rag/test_ledger_harvesting_l1_and_l2.py tests/unit/test_tool_evidence_extractor.py tests/unit/multi_agent/ -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add app/core/tool_engine/tool_evidence_extractor.py app/agents/coder_agent.py app/multi_agent/contracts.py app/multi_agent/policy_reviewer_agent.py app/multi_agent/hub_orchestrator.py tests/unit/rag/test_ledger_harvesting_l1_and_l2.py
git commit -m "feat(rag): harvest retrieved citation ledgers automatically across L1 and L2 pipelines"
```

---

### Task 4: System 2 Deterministic Citation Guardrail (`app/core/guardrails/citation_guardrail.py`)

**Files:**
- Create: `app/core/guardrails/citation_guardrail.py`
- Test: `tests/unit/guardrails/test_citation_guardrail.py`

**Interfaces:**
- Consumes: `CitationRecord` dicts from `AuditState["retrieved_citations"]`
- Produces: `CitationGuardResult`, `enforce_citation_grounding(text, ledger, strict=True) -> CitationGuardResult`

- [ ] **Step 1: Write the failing test**

```python
# tests/unit/guardrails/test_citation_guardrail.py
from app.core.guardrails.citation_guardrail import enforce_citation_grounding


def _sample_ledger():
    return [
        {
            "citation_id": "law_11223344",
            "source_type": "law_rag",
            "source_doc": "行政法规/医疗保障基金使用监督管理条例.pdf",
            "section_path": "",
            "page_num": 5,
            "law_title": "医疗保障基金使用监督管理条例",
            "article_num": "第十五条",
            "snippet": "第十五条 定点医药机构不得分解住院、挂床住院。",
            "content_hash": "aabbccddeeff",
        }
    ]


def test_expands_valid_cite_id_and_strips_fabricated_cite_id():
    text = "依据 [CITE:law_11223344] 构成违规，另参考 [CITE:law_deadbeef]。"
    res = enforce_citation_grounding(text, _sample_ledger(), strict=True)
    assert "《医疗保障基金使用监督管理条例》第十五条" in res.sanitized_text
    assert "law_11223344" in res.verified_ids
    assert "law_deadbeef" not in res.sanitized_text
    assert any("law_deadbeef" in b for b in res.blocked_citations)
    assert res.passed is False


def test_allows_grounded_freeform_citation_and_blocks_hallucinated_statute():
    text = (
        "本案违反《医疗保障基金使用监督管理条例》第十五条，"
        "同时涉嫌触犯《中华人民共和国医保反欺诈特别法》第九十九条。"
    )
    res = enforce_citation_grounding(text, _sample_ledger(), strict=True)
    assert "《医疗保障基金使用监督管理条例》第十五条" in res.sanitized_text
    assert "《中华人民共和国医保反欺诈特别法》第九十九条" not in res.sanitized_text
    assert "[已拦截未核验法规引用]" in res.sanitized_text
    assert any("医保反欺诈特别法" in b for b in res.blocked_citations)


def test_blocks_hallucinated_article_number_on_real_law():
    text = "本案依据《医疗保障基金使用监督管理条例》第八十八条处罚。"
    res = enforce_citation_grounding(text, _sample_ledger(), strict=True)
    assert "第八十八条" not in res.sanitized_text
    assert len(res.blocked_citations) == 1
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/unit/guardrails/test_citation_guardrail.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'app.core.guardrails.citation_guardrail'`

- [ ] **Step 3: Write minimal implementation**

```python
# app/core/guardrails/citation_guardrail.py
from __future__ import annotations

import re
from typing import Any, Dict, List, Set, Tuple
from pydantic import BaseModel, Field

_CITE_TOKEN_RE = re.compile(r"\[CITE:([a-z]+_[a-f0-9]+)\]")
_FREEFORM_STATUTE_RE = re.compile(
    r"《(?P<title>[^》]{2,45})》"
    r"(?:（[^）]{1,25}）)?"
    r"(?P<article>第[一二三四五六七八九十百千0-9]+条(?:第[一二三四五六七八九十0-9]+款)?)?"
)
_REDACTED_TAG = "[已拦截未核验法规引用]"


class CitationGuardResult(BaseModel):
    passed: bool
    sanitized_text: str
    verified_ids: List[str] = Field(default_factory=list)
    blocked_citations: List[str] = Field(default_factory=list)


def _format_authoritative_citation(rec: Dict[str, Any]) -> str:
    title = rec.get("law_title") or rec.get("source_doc") or "法规条款"
    article = rec.get("article_num") or ""
    page = f", 第{rec['page_num']}页" if rec.get("page_num") else ""
    origin = "向量库实查" if rec.get("source_type") in {"law_rag", "vector_rag"} else "规则库基准"
    return f"《{title}》{article}（[{origin}] 来源: {rec.get('source_doc', '')}{page}, ID: {rec['citation_id']}）"


def _resolve_cite_markers(
    text: str,
    ledger_by_id: Dict[str, Dict[str, Any]],
) -> Tuple[str, Set[str], List[str]]:
    verified: Set[str] = set()
    blocked: List[str] = []

    def _replace(match: re.Match[str]) -> str:
        cid = match.group(1)
        rec = ledger_by_id.get(cid)
        if rec is None:
            blocked.append(f"[CITE:{cid}]")
            return _REDACTED_TAG
        verified.add(cid)
        return _format_authoritative_citation(rec)

    return _CITE_TOKEN_RE.sub(_replace, text), verified, blocked


def _record_matches_statute(rec: Dict[str, Any], title: str, article: str) -> bool:
    haystack = " ".join(
        str(rec.get(k) or "")
        for k in ("law_title", "source_doc", "section_path", "snippet")
    )
    if title not in haystack:
        return False
    if not article:
        return True
    art_haystack = " ".join(str(rec.get(k) or "") for k in ("article_num", "section_path", "snippet"))
    return article in art_haystack


def _audit_freeform_statutes(
    text: str,
    ledger: List[Dict[str, Any]],
    strict: bool,
) -> Tuple[str, Set[str], List[str]]:
    verified: Set[str] = set()
    blocked: List[str] = []

    def _check(match: re.Match[str]) -> str:
        full = match.group(0)
        title = match.group("title").strip()
        article = (match.group("article") or "").strip()
        for rec in ledger:
            if _record_matches_statute(rec, title, article):
                if rec.get("citation_id"):
                    verified.add(str(rec["citation_id"]))
                return full
        blocked.append(full)
        return _REDACTED_TAG if strict else full

    return _FREEFORM_STATUTE_RE.sub(_check, text), verified, blocked


def enforce_citation_grounding(
    text: str,
    ledger: List[Dict[str, Any]],
    strict: bool = True,
) -> CitationGuardResult:
    """System 2 确定性法条引用门禁：反查合法 ID、拦截伪造 ID 与未召回的编造条款。"""
    if not text:
        return CitationGuardResult(passed=True, sanitized_text="")

    ledger_list = [r for r in (ledger or []) if isinstance(r, dict)]
    ledger_by_id = {str(r["citation_id"]): r for r in ledger_list if r.get("citation_id")}

    expanded_text, id_verified, id_blocked = _resolve_cite_markers(text, ledger_by_id)
    final_text, free_verified, free_blocked = _audit_freeform_statutes(expanded_text, ledger_list, strict=strict)

    all_blocked = id_blocked + free_blocked
    all_verified = sorted(id_verified | free_verified)
    return CitationGuardResult(
        passed=(len(all_blocked) == 0),
        sanitized_text=final_text,
        verified_ids=all_verified,
        blocked_citations=all_blocked,
    )
```

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m pytest tests/unit/guardrails/test_citation_guardrail.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add app/core/guardrails/citation_guardrail.py tests/unit/guardrails/test_citation_guardrail.py
git commit -m "feat(guardrail): add deterministic System 2 citation guardrail blocking hallucinated clauses"
```

---

### Task 5: Wire Citation Guardrail & Chapter 6 Provenance Table into Reporting Pipeline

**Files:**
- Modify: `app/reporting/traceability_section_builder.py:108-143`
- Modify: `app/reporting/report_renderer.py:145-249`
- Modify: `app/reporting/reporter_node_orchestrator.py:111-138`
- Test: `tests/unit/reporting/test_report_citation_provenance.py`

**Interfaces:**
- Consumes: `enforce_citation_grounding`, `build_policy_registry_citations`, `merge_citation_ledgers`
- Produces: Grounded Chapter 4 conclusion (0% hallucinated statutes), origin-tagged Chapter 1 policy basis (`[向量库实查]` vs `[静态规则兜底]`), and Chapter 6 Citation Provenance Audit Table (`Citation ID | 来源类型 | 文档 / 页码 / 章节 | 内容哈希`)

- [ ] **Step 1: Write the failing test**

```python
# tests/unit/reporting/test_report_citation_provenance.py
from app.reporting.report_renderer import AuditReportRenderer


def test_renderer_renders_vector_provenance_table_and_blocks_hallucinated_clause():
    renderer = AuditReportRenderer()
    vector_ledger = [
        {
            "citation_id": "law_55aa66bb",
            "source_type": "law_rag",
            "source_doc": "行政法规/医疗保障基金使用监督管理条例.pdf",
            "section_path": "第三章",
            "page_num": 5,
            "law_title": "医疗保障基金使用监督管理条例",
            "article_num": "第十五条",
            "snippet": "第十五条 严禁分解住院。",
            "content_hash": "deadbeef1234",
        }
    ]
    report = renderer.render(
        user_question="排查分解住院违规",
        llm_conclusion="依据 [CITE:law_55aa66bb] 存在违规，另触犯《虚假医保特别法》第九十九条。",
        raw_data=[{"psn_no": "P1", "medfee_sumamt": 1200.0}],
        sql_query="SELECT psn_no, medfee_sumamt FROM fqz_gz_jzsj_all_ql",
        total_amount=1200.0,
        finding_count=1,
        audit_metadata={"trace_id": "TR-1", "retrieved_citations": vector_ledger},
    )

    assert "[向量库实查]" in report.markdown
    assert "law_55aa66bb" in report.markdown
    assert "deadbeef1234" in report.markdown
    assert "《虚假医保特别法》第九十九条" not in report.markdown
    assert "[已拦截未核验法规引用]" in report.markdown
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/unit/reporting/test_report_citation_provenance.py -v`
Expected: FAIL (`assert "[向量库实查]" in report.markdown` fails and hallucinated clause leaks into markdown)

- [ ] **Step 3: Write minimal implementation**

1. In `app/reporting/traceability_section_builder.py`: add helper `build_citation_provenance_table(citations: list[dict]) -> str` (`<= 25` lines) and append it inside `build_traceability_section(metadata)` whenever `metadata.get("retrieved_citations")` is non-empty, rendering:
   `| Citation ID | 来源类型 | 文档 / 页码 / 章节 | 内容哈希 |`
2. In `app/reporting/report_renderer.py`:
   - Extract helper `_apply_citation_guardrail(policy_basis, llm_conclusion, audit_metadata)` (`<= 35` lines):
     - Reads `retrieved = (audit_metadata or {}).get("retrieved_citations") or []`.
     - Merges `retrieved` with `[r.model_dump(mode="json") for r in build_policy_registry_citations(policy_basis or "")]` via `merge_citation_ledgers`.
     - Runs `enforce_citation_grounding(llm_conclusion, full_ledger, strict=True)`.
     - Returns `(tagged_policy_basis, guard_res.sanitized_text, updated_meta)` where `updated_meta` is a shallow copy carrying `verified_citation_count`, `blocked_citation_count`, and `retrieved_citations = full_ledger`, and `tagged_policy_basis` prefixes `[向量库实查]` entries when `law_rag`/`vector_rag` hits exist or `[静态规则兜底]` otherwise.
3. In `app/reporting/reporter_node_orchestrator.py`: construct `audit_meta = {**dict(getattr(last_ai, "additional_kwargs", {}) or {}), "retrieved_citations": list(state.get("retrieved_citations") or [])}` without mutating `last_ai.additional_kwargs`, and pass it to `report_renderer.render(...)`.

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m pytest tests/unit/reporting/test_report_citation_provenance.py tests/unit/test_policy_matcher.py tests/unit/test_refactoring_deep_modules_and_tdd.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add app/reporting/traceability_section_builder.py app/reporting/report_renderer.py app/reporting/reporter_node_orchestrator.py tests/unit/reporting/test_report_citation_provenance.py
git commit -m "feat(reporting): enforce System 2 citation guardrail and render Chapter 6 provenance table"
```

---

### Task 6: Adversarial End-to-End Zero-Hallucination & Multi-Turn Isolation Verification Suite

**Files:**
- Create: `tests/unit/guardrails/test_citation_provenance_e2e.py`

**Interfaces:**
- Consumes: `_render_law_report`, `ToolEvidenceExtractor`, `AuditReportRenderer`, `create_turn_reset_patch`
- Produces: End-to-end automated regression gate verifying 0% hallucinated citation leakage across retrieval, ledger harvesting, reporting, and multi-turn resets

- [ ] **Step 1: Write the end-to-end adversarial test suite**

```python
# tests/unit/guardrails/test_citation_provenance_e2e.py
from app.core.state_governance import create_turn_reset_patch
from app.core.tool_engine.tool_evidence_extractor import ToolEvidenceExtractor
from app.reporting.report_renderer import AuditReportRenderer
from app.skills.federated.law_rag_tools import _render_law_report


def test_end_to_end_law_rag_to_report_zero_hallucination():
    law_payload = {
        "text_results": [
            {
                "source": "行政法规/医疗保障基金使用监督管理条例.pdf",
                "page_num": 12,
                "text": "第十九条 参保人员不得转卖医保药品。",
            }
        ],
        "table_results": [],
    }
    tool_output = _render_law_report(law_payload, query="转卖药品", top_k=5)
    processed = ToolEvidenceExtractor().process(
        results=[({"id": "tc1", "name": "query_law_database"}, tool_output)],
        state={"sql_history": [], "raw_data": "", "retrieved_citations": []},
    )
    assert len(processed.retrieved_citations) == 1
    cid = processed.retrieved_citations[0]["citation_id"]

    llm_draft = (
        f"核查确认存在倒药套现，依据 [CITE:{cid}] 应依法追缴；"
        "同时模型幻觉编造了 [CITE:law_00000000] 与《虚构医保处罚法》第七十七条。"
    )
    rendered = AuditReportRenderer().render(
        user_question="排查参保人倒卖医保药品行为",
        llm_conclusion=llm_draft,
        raw_data=[{"psn_no": "P1", "medfee_sumamt": 800.0}],
        sql_query="SELECT psn_no, medfee_sumamt FROM fqz_fymx_test",
        total_amount=800.0,
        finding_count=1,
        audit_metadata={"trace_id": "E2E-1", "retrieved_citations": processed.retrieved_citations},
    )

    assert "第十九条" in rendered.markdown
    assert "第12页" in rendered.markdown
    assert cid in rendered.markdown
    assert "law_00000000" not in rendered.markdown
    assert "《虚构医保处罚法》第七十七条" not in rendered.markdown
    assert rendered.audit_metadata["blocked_citation_count"] == 2
    assert rendered.audit_metadata["verified_citation_count"] >= 1


def test_turn_reset_prevents_turn1_citations_validating_turn2_hallucination():
    turn1_state = {
        "retrieved_citations": [
            {
                "citation_id": "law_aaaa1111",
                "source_type": "law_rag",
                "source_doc": "法律/中华人民共和国刑法.pdf",
                "law_title": "中华人民共和国刑法",
                "article_num": "第二百六十六条",
                "snippet": "第二百六十六条 诈骗公私财物...",
                "content_hash": "111122223333",
            }
        ],
        "metadata": {},
    }
    reset = create_turn_reset_patch(turn1_state)
    assert reset["retrieved_citations"] == []

    rendered = AuditReportRenderer().render(
        user_question="核查门诊退费冲正笔数",
        llm_conclusion="依据《中华人民共和国刑法》第二百六十六条移送司法。",
        raw_data=[{"psn_no": "P2", "det_item_fee_sumamt": -29.7}],
        sql_query="SELECT psn_no, det_item_fee_sumamt FROM fqz_fymx_test WHERE det_item_fee_sumamt < 0",
        total_amount=-29.7,
        finding_count=1,
        audit_metadata={"trace_id": "E2E-2", "retrieved_citations": reset["retrieved_citations"]},
    )
    assert "《中华人民共和国刑法》第二百六十六条" not in rendered.markdown
```

- [ ] **Step 2: Run full end-to-end and repository regression verification**

Run:
`python -m pytest tests/unit/rag/ tests/unit/guardrails/test_citation_guardrail.py tests/unit/guardrails/test_citation_provenance_e2e.py tests/unit/reporting/test_report_citation_provenance.py tests/unit/multi_agent/ tests/unit/test_law_rag_tools.py -v`
Expected: PASS

- [ ] **Step 3: Commit**

```bash
git add tests/unit/guardrails/test_citation_provenance_e2e.py
git commit -m "test(guardrail): add end-to-end adversarial citation provenance and multi-turn isolation tests"
```
