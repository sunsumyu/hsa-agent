# Zero-Hallucination Document Traceability & Citation Guardrail Design Spec

> **Status:** Ready for Planning / Implementation  
> **Date:** 2026-11-26  
> **Scope:** Close the last probabilistic hallucination gap in Argus by introducing a deterministic **System 2 Citation Guardrail** (`[CITE:<id>]` Marker Resolution + Turn Retrieval Ledger + Free-Text Citation Whitelist Interception + Chapter 6 Provenance Table) across Ingestion, RAG Retrieval, `L1`/`L2` Tool Execution, and Deterministic Report Rendering.

---

## 1. Problem Statement & Current Gaps

Argus already enforces mathematical zero-hallucination guarantees on ClickHouse SQL schemas (`SQLGuardian` + `SchemaTruthValidator`) and numerical metrics (`AuditMetricEvaluator`). However, legal and policy citations remain partially probabilistic:

1. **Missing Deterministic Chunk IDs at Retrieval Time**: `render_rag_report` ([rag_fusion_ranker.py](file:///f:/chain/argus-agent/app/core/rag/rag_fusion_ranker.py#L225-L241)) and `_render_law_report` ([law_rag_tools.py](file:///f:/chain/argus-agent/app/skills/federated/law_rag_tools.py#L42-L76)) output human-readable `[来源: ...]` headers without stable `[CITE:<id>]` handles or SHA-256 content fingerprints.
2. **No Retrieval Ledger in `AuditState`**: [tool_evidence_extractor.py](file:///f:/chain/argus-agent/app/core/tool_engine/tool_evidence_extractor.py) captures SQL queries and ClickHouse rows but discards `query_law_database` / `query_knowledge_base` provenance metadata.
3. **No Post-Generation Citation Verification**: Chapter 4 (`核查结论`) allows LLM free-text without verifying whether every cited `《法规》第X条` actually exists in the current turn's retrieved chunks.
4. **Static Policy Masking**: Chapter 1 (`政策依据`) unconditionally renders static `match_policies()` results ([report_renderer.py](file:///f:/chain/argus-agent/app/reporting/report_renderer.py#L178-L180)) without surfacing whether a citation came from dynamic vector retrieval (`[向量库实查]`) or static rule fallback (`[静态规则兜底]`), and Chapter 6 ([traceability_section_builder.py](file:///f:/chain/argus-agent/app/reporting/traceability_section_builder.py)) lacks a per-citation provenance table.

---

## 2. Target Architecture (System 2 Citation Sandbox)

```mermaid
flowchart TD
    Ingest["1. Ingestion & Chunking (chunk_and_ingest_corpus.py): doc_id, source, heading_path, law_title, article_num, content_hash"] --> VDB[("Vector / Law RAG Store")]

    VDB --> Retrieval["2. Retrieval Anchoring (rag_fusion_ranker.py / law_rag_tools.py): Stamp CITE ID and SHA-256 hash"]
    Retrieval --> Ledger["3. Turn Retrieval Ledger (AuditState.retrieved_citations): Captured by ToolEvidenceExtractor (L1) & PolicyReviewer (L2)"]

    LLM["4. LLM Reasoning: Outputs CITE IDs or free-text statutes"] --> Guard["5. System 2 Citation Guardrail (citation_guardrail.py): Expand valid IDs, strip fake IDs, block ungrounded statutes"]
    Ledger --> Guard

    Guard --> Render["6. Deterministic Report Rendering: Ch.1 origin tags, Ch.4 verified conclusion, Ch.6 Provenance Audit Table"]
```

---

## 3. Core Data Contracts (`app/core/rag/citation_ledger.py`)

```python
class CitationRecord(BaseModel):
    citation_id: str                                         # e.g. "law_a1b2c3d4" | "rag_e5f6a7b8" | "pol_11223344"
    source_type: Literal["vector_rag", "law_rag", "policy_registry"]
    source_doc: str                                          # e.g. "行政法规/医疗保障基金使用监督管理条例.pdf"
    section_path: str = ""                                   # e.g. "第一编 > 第三章 > 第十五条"
    page_num: Optional[int] = None
    law_title: str = ""                                      # Canonical title inside 《...》
    article_num: str = ""                                    # e.g. "第十五条"
    snippet: str = ""                                        # Verbatim retrieved chunk excerpt (<= 300 chars)
    content_hash: str = ""                                   # SHA-256[:12] tamper-evident fingerprint
```

### Reducer Contract (`merge_citation_ledgers`)
* When `right == []` explicitly (specifically emitted by `state_governance.create_turn_reset_patch` at turn boundary), the ledger resets to `[]`.
* During intra-turn multi-step execution (e.g., an RAG call followed by a SQL-only `CoderAgent` step), non-RAG steps **omit** `"retrieved_citations"` from their state patch (or carry forward the existing turn ledger) so earlier RAG hits in the same turn are never accidentally wiped.
* Otherwise, `left` and `right` are merged and deduplicated by `citation_id`.

---

## 4. System 2 Verification Rules (`app/core/guardrails/citation_guardrail.py`)

1. **ID-First Authoritative Rendering (`resolve_cite_markers`)**:
   - Every `[CITE:<id>]` found in LLM output is looked up in `ledger_by_id`.
   - If found: deterministically expanded by Python into `《{law_title or source_doc}》{article_num}（[{origin}] 来源: {source_doc}{page_note}, ID: {citation_id}）`.
   - If **not found** in the current turn's ledger: replaced with `[已拦截未核验法规引用]` and recorded in `CitationGuardResult.blocked_citations`.
2. **Free-Text Statute Whitelist Gate (`audit_freeform_citations`)**:
   - Extracts all unanchored mentions matching `《([^》]{2,45})》(?:（[^）]{1,25}）)?(第[一二三四五六七八九十百千0-9]+条(?:第[一二三四五六七八九十0-9]+款)?)?`.
   - A mention is **verified** if and only if at least one `CitationRecord` in the turn ledger matches `law_title` (across `law_title`, `source_doc`, `section_path`, `snippet`) AND, if an `article_num` was cited, that exact article number appears in the matching record's `article_num`, `section_path`, or `snippet`.
   - Unverified mentions in `strict=True` mode are replaced with `[已拦截未核验法规引用]` and appended to `CitationGuardResult.blocked_citations`.
3. **Turn Isolation Invariant**:
   - `create_turn_reset_patch` resets `retrieved_citations: []` so Turn 1's retrieved clauses can never validate a Turn 2 hallucination.

---

## 5. Architecture & Compatibility Constraints

- **10-Second Gate Compliance ([ARCHITECTURE_REFACTORING_GUIDE.md](file:///f:/chain/argus-agent/docs/ARCHITECTURE_REFACTORING_GUIDE.md))**: Every new or modified function is `<= 50` lines, with zero `# 1. / # 2.` step comments, zero `state.pop()` or in-place mutation of passed-in state/metadata dicts, zero raw SQL substring checks, and zero hardcoded statutory articles in guardrail logic.
- **Backward Compatibility**: All 1,323 existing unit tests remain green. In legacy tests or flows that do not invoke RAG tools, `AuditReportRenderer` seeds the `policy_registry` layer of the turn ledger from `match_policies()` so legitimate deterministic policy references remain allowed while fabricated statutes (e.g. `《虚假医保特别法》第九十九条`) are 100% blocked.
