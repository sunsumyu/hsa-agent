# Full-Stack Heterogeneous Multi-Agent Architecture Design Spec

> **Status:** Approved for Planning  
> **Date:** 2026-11-25  
> **Scope:** Scheme B — Adaptive `L0 / L1 / L2` Routing + Context-Isolated Specialist Multi-Agent Cluster (`LeadOrchestrator`, `GraphDetective`, `SQLAuditor`, `PolicyReviewer`) + Neo4j & Sideload Guardrail Closure

---

## 1. Background & Necessity Assessment

Empirical inspection of the `argus-agent` repository identified a structural mismatch between implemented domain capabilities and the active runtime orchestration:

1. **Tool Space Bottleneck (`18+` Tools Pruned to `6`):** [tools.py](file:///f:/chain/argus-agent/app/skills/federated/tools.py) exposes 18+ domain tools across ClickHouse SQL, Neo4j Cypher fraud-ring traversal, statistical anomaly detection, medical code expansion, and statutory RAG. However, [coder_agent.py](file:///f:/chain/argus-agent/app/agents/coder_agent.py#L96-L103) hardcodes `CORE_CODER_TOOLS` to 6 tools to prevent tool-selection degradation and prompt bloat in a single agent.
2. **Cross-Dialect Context Interference (`Cypher` vs. `ClickHouse SQL`):** [federated_graph_executor.py](file:///f:/chain/argus-agent/app/skills/federated/federated_graph_executor.py) implements cross-database sideloading (`Neo4j -> ClickHouse Memory table fqz_temp_sl_*`), yet exposing both `fqz_*` relational DDL and `Patient/Hospital/Phone` graph ontology inside one agent causes syntax cross-contamination.
3. **Sequential Sweep Latency & Confirmation Bias:** Comprehensive hospital sweeps across 5+ violation archetypes time out and suffer context rot when executed sequentially in one message history; furthermore, wide-net SQL hits (e.g., 4,613 gender-drug records in `fqz_fymx_test`) require an independent reviewer stripped of prior SQL generation bias to flag clinical exemptions and statutory basis.
4. **Physical Closure Gaps Identified:**
   - [docker-compose.yml](file:///f:/chain/argus-agent/docker-compose.yml) provisions `clickhouse` only and lacks a `neo4j` service.
   - [seed_golden_benchmark_fixtures.py](file:///f:/chain/argus-agent/scripts/seed_golden_benchmark_fixtures.py) lacks deterministic shared-phone fraud-ring ground-truth records across ClickHouse and Neo4j.
   - [schema_truth_validator.py](file:///f:/chain/argus-agent/app/skills/schema/schema_truth_validator.py#L106-L131) rejects queries joining dynamic sideload tables (`fqz_temp_sl_*`) because their `id` column is not registered in static `schema_registry.yaml`.

---

## 2. Architecture Overview

Argus adopts an **Adaptive Three-Tier Architecture** so routine single-table queries remain low-latency while cross-database fraud rings, multi-dimension sweeps, and statutory exemption audits activate true context-isolated multi-agent collaboration:

- **Tier `L0_FAST` (0 LLM):** Deterministic `ActionCache` and `FastRouter` rule bypass.
- **Tier `L1_SOLO_SQL` (Single Core + Symbolic Gates):** Routine single/dual-table ClickHouse queries continue through the existing hardened `PLANNER -> SQLEXEC` path with zero regression.
- **Tier `L2_MULTI_AGENT` (Heterogeneous Specialist Hub):** Triggered on (a) federated graph / fraud-ring / shared-phone queries, (b) comprehensive multi-archetype hospital/regional inspection sweeps, or (c) explicit clinical/policy exemption verification requests. Routes directly from `ALIGNER` to `MULTI_AGENT_HUB`, then converges into `CONSOLIDATOR -> REPORTER` so `AuditMetricEvaluator` deterministic accounting and SSE `REPORTER` streaming invariants remain 100% preserved.

```mermaid
flowchart TD
    In(["User Query"]) --> Aligner["ALIGNER<br/>Coreference + TierClassifier"]
    Aligner -- "L0_FAST / Synthesis" --> Fast["Deterministic Bypass"]
    Aligner -- "L1_SOLO_SQL" --> L1["Existing Hardened SQL Flow<br/>(PLANNER -> SQLEXEC)"]
    Aligner -- "L2_MULTI_AGENT" --> Hub["MULTI_AGENT_HUB<br/>(MultiAgentHubOrchestrator)"]

    subgraph Specialists ["Context-Isolated Specialist Subagents (Ephemeral Stacks)"]
        GraphAg["GraphDetectiveSubagent<br/>Neo4j Ontology Only + Cypher/Sideload Tools"]
        SqlPool["SQLAuditorSubagent Pool (1..N via asyncio.gather)<br/>Scoped Table DDL + Sideload Temp Table + SQL/Algo Tools"]
        PolAg["PolicyReviewerSubagent<br/>Stripped Reasoning + Law/RAG/ICD Tools"]
        GraphAg -- "GraphClueArtifact (fqz_temp_sl_*)" --> SqlPool
        SqlPool -- "List[SQLAuditArtifact]" --> PolAg
    end

    Hub --> Specialists
    Fast --> Post["CONSOLIDATOR -> REPORTER<br/>Deterministic AuditMetricEvaluator + SSE Output"]
    L1 --> Post
    Specialists --> Post
```

---

## 3. Specialist Isolation Matrix & Data Contracts

Every specialist runs inside an isolated invocation context (`messages` local to that subagent, discarded immediately upon completion) and communicates strictly via immutable Pydantic V2 contracts defined in `app/multi_agent/contracts.py`:

| Component | Allowed Context Window | Bound Tools | Output Contract |
| :--- | :--- | :--- | :--- |
| **`TierClassifier` & `HubPlanner`** | Resolved user query + registered archetype names (no DDL, no graph ontology) | None (deterministic decomposition + optional lightweight LLM fallback) | `OrchestrationPlan(tier, requires_graph, requires_policy_review, subtasks)` |
| **`GraphDetectiveSubagent`** | **Only** `Neo4jOntologyProvider` (`Patient`, `Hospital`, `Phone`, `VISITED`, `HAS_PHONE`); **0 relational table names** | `query_fraud_ring`, `federated_graph_sideloader` | `GraphClueArtifact(succeeded, degraded_to_relational, temp_table, entity_count, cypher_used, summary)` |
| **`SQLAuditorSubagent`** | **Only** `SubTaskSpec` + `SceneTableSelector` 1-2 target table DDLs + `GraphClueArtifact.temp_table` (or relational fallback instruction) | `execute_audit_sql`, `calculator`, `run_anomaly_detection`, `audit_medical_rule`, `get_table_schema` | `SQLAuditArtifact(subtask_id, sql_query, raw_data, row_count, total_amount, validated, error)` |
| **`PolicyReviewerSubagent`** | **Only** structured finding summaries from `SQLAuditArtifact` + user query (**zero prior CoT or SQL trial history**) | `query_knowledge_base`, `query_law_database`, `expand_medical_codes`, `check_audit_governance` + YAML registry fallback | `ReviewVerdictArtifact(exemption_notes, statutory_citations, risk_level, adjusted_summary)` |

---

## 4. Infrastructure, Guardrails & Graceful Degradation

1. **AST Guardrail Sideload Seam (`schema_truth_validator.py` & `sql_ast_security_auditor.py`):**
   - Any table matching `^fqz_temp_sl_[a-z0-9_]+$` is recognized as an authorized ephemeral federated sideload table exposing column `{"id"}`.
   - `SQLASTSecurityAuditor.audit_expected_table` continues to enforce that the primary ClickHouse business table (`expected_table`) is present when joined with `fqz_temp_sl_*`.
2. **Docker & Dual-Store Fraud-Ring Fixtures (`docker-compose.yml` & `fraud_ring_fixture_builder.py`):**
   - Provision `neo4j:5.18-community` alongside `clickhouse-server`.
   - Seed two deterministic shared-phone fraud rings (`GOLDEN_RING_A` on `13800009901` with 3 patients × `¥600.00` = `¥1,800.00`; `GOLDEN_RING_B` on `13800009902` with 3 patients × `¥600.00` = `¥1,800.00`; exact combined ground truth: **6 records / 6 patients / `¥3,600.00`**) into `fqz_gz_jzsj_all_ql` and sync to Neo4j when reachable.
3. **Offline / Degraded Resilience (`MAX_RETRIES = 1`):**
   - Each specialist obeys `MAX_RETRIES = 1` (at most 1 self-correction turn on tool/gate error).
   - If Neo4j is unreachable in CI or local lightweight mode, `GraphDetectiveSubagent` catches the connection failure without crashing and sets `degraded_to_relational=True`, instructing `SQLAuditorSubagent` to execute an equivalent ClickHouse self-aggregation on `tel` (`GROUP BY tel HAVING uniqExact(psn_no) > 1`).
4. **Code Quality & Gate Compliance:**
   - All new modules strictly satisfy `ARCHITECTURE_REFACTORING_GUIDE.md`: functions <= 50 lines, no in-place `state` mutation (`state.pop()` / `state[k] = v`), no raw SQL string matching, and no inline hardcoded legal statutes.

---

## 5. Verification Criteria

1. **Unit Test Suite:** 100% pass across sideload AST guardrail tests, fixture builder tests, tier classifier tests, isolated prompt verification tests (asserting `GraphDetective` prompt contains zero `fqz_` table strings and `PolicyReviewer` prompt contains zero SQL trial logs), parallel `SQLAuditor` isolation tests, and `MULTI_AGENT_HUB` graph routing tests.
2. **Regression Safety:** Existing unit tests for `graph_route_coordinator`, `sql_guardian`, and `chat_stream_coordinator` pass without regression.
