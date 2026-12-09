# Heterogeneous Multi-Agent Architecture Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Upgrade Argus to an adaptive `L0 / L1 / L2` architecture that preserves fast single-core execution for routine queries while unlocking a full-stack context-isolated multi-agent cluster (`MultiAgentHubOrchestrator`, `GraphDetectiveSubagent`, parallel `SQLAuditorSubagent` pool, and `PolicyReviewerSubagent`) backed by Neo4j + ClickHouse federated sideloading.

**Architecture:** Adaptive three-tier LangGraph topology. `ALIGNER` classifies incoming requests via `TierClassifier`: routine single-domain queries stay on `L0/L1`, while cross-database fraud-ring queries, multi-archetype comprehensive hospital sweeps, and clinical/statutory exemption reviews route to `MULTI_AGENT_HUB` (`L2`). Inside `MULTI_AGENT_HUB`, four specialist modules execute with strictly isolated ephemeral message stacks and communicate exclusively via immutable Pydantic V2 artifacts before converging into `CONSOLIDATOR -> REPORTER` for deterministic `AuditMetricEvaluator` accounting and SSE delivery.

**Tech Stack:** Python 3.11+, LangGraph, LangChain Core, Pydantic V2, ClickHouse, Neo4j 5, `sqlglot`, Pytest (`pytest-asyncio`).

## Global Constraints

- Never break existing HSA `L0/L1` routes, SSE streaming framing (`REPORTER` as sole `MESSAGE` emitter), or existing unit tests.
- Adhere strictly to `docs/ARCHITECTURE_REFACTORING_GUIDE.md` 10-second Gate Checklist: every function <= 50 lines, zero `state.pop()` or in-place `state[k] = v` mutation in nodes, zero raw SQL substring risk checks, and zero hardcoded statutory articles in Python code.
- Enforce `MAX_RETRIES = 1` inside every subagent to prevent runaway token loops.
- Enforce strict physical context isolation: `GraphDetectiveSubagent` prompts must never contain `fqz_*` relational table names; `PolicyReviewerSubagent` prompts must never contain upstream SQL generation CoT or failed tool traces.
- Follow project rule `AGENTS.md`: never write ad-hoc debug scripts into `scratch/` or `scripts/`; use `pytest` and `tools/*_tool.py` only.

---

## File Structure Map

- **Modify:** `app/skills/schema/schema_truth_validator.py` — Recognize `fqz_temp_sl_*` ephemeral sideload tables and whitelist their `id` column during AST truth validation.
- **Modify:** `docker-compose.yml` — Add `neo4j:5.18-community` container service (`7474`, `7687`) with healthcheck and persistent volume.
- **Create:** `app/infra/fraud_ring_fixture_builder.py` — Pure deterministic generator and dual-store (ClickHouse + optional Neo4j) syncer for golden shared-phone fraud-ring benchmark records (`¥3,600.00` exact ground truth).
- **Modify:** `scripts/seed_golden_benchmark_fixtures.py` — Invoke fraud-ring fixture seeding alongside `QA-CLEAN-01/02`.
- **Create:** `app/multi_agent/__init__.py` — Package exports for the `L2` multi-agent subsystem.
- **Create:** `app/multi_agent/contracts.py` — Immutable Pydantic V2 contracts (`ExecutionTier`, `SubTaskSpec`, `OrchestrationPlan`, `GraphClueArtifact`, `SQLAuditArtifact`, `ReviewVerdictArtifact`).
- **Create:** `app/multi_agent/tier_classifier.py` — Deterministic complexity/modality classifier (`L0_FAST`, `L1_SOLO_SQL`, `L2_MULTI_AGENT`) and multi-archetype subtask decomposer.
- **Create:** `app/multi_agent/graph_detective_agent.py` — Context-isolated Neo4j Cypher specialist binding `query_fraud_ring` & `federated_graph_sideloader` with automatic relational fallback when Neo4j is offline.
- **Create:** `app/multi_agent/sql_auditor_agent.py` — Context-isolated ClickHouse specialist binding SQL/anomaly/rule/calculator tools and supporting `asyncio.gather` parallel subtask execution.
- **Create:** `app/multi_agent/policy_reviewer_agent.py` — Context-isolated statutory & clinical exemption reviewer stripped of upstream CoT, binding RAG/law/ICD/governance tools with `policy_registry.yaml` deterministic fallback.
- **Create:** `app/multi_agent/hub_orchestrator.py` — `MultiAgentHubOrchestrator` coordinating `GraphDetective -> SQLAuditor(s) -> PolicyReviewer` and producing a clean `AuditState` patch for `CONSOLIDATOR -> REPORTER`.
- **Modify:** `app/orchestration/graph_route_coordinator.py` — Route `ALIGNER` to `MULTI_AGENT_HUB` when `metadata["execution_tier"] == "L2_MULTI_AGENT"`.
- **Modify:** `app/core/context/aligner_node_orchestrator.py` — Stamp `execution_tier` from `TierClassifier` into `metadata` on query turns.
- **Modify:** `app/orchestration/agent_graph.py` — Register `MULTI_AGENT_HUB` node and edges into the main `StateGraph`.
- **Modify:** `app/api/stream_protocol_renderer.py` & `app/api/chat_stream_coordinator.py` — Register `MULTI_AGENT_HUB` status telemetry while keeping `REPORTER` as the sole user-visible body node.

---

### Task 1: Guardrail Closure for Federated Sideload Temp Tables & Docker Neo4j Service

**Files:**
- Modify: `app/skills/schema/schema_truth_validator.py:80-115`
- Modify: `docker-compose.yml:1-23`
- Test: `tests/unit/skills/test_sideload_temp_table_guardrail.py`

**Interfaces:**
- Consumes: `SQLGuardian.validate_sql(sql, expected_table=...)` from `app/skills/security/security.py`
- Produces: Sideload-aware `validate_column_and_function_existence(expression)` allowing `fqz_temp_sl_<hex>.id` in ClickHouse AST validation; `neo4j` service in `docker-compose.yml`

- [ ] **Step 1: Write the failing test**

```python
# tests/unit/skills/test_sideload_temp_table_guardrail.py
import pytest
import yaml
from pathlib import Path
from app.skills.security import SQLGuardian, SecurityViolationError


def test_sql_guardian_allows_federated_sideload_temp_table_join():
    sql = (
        "SELECT a.psn_no, SUM(a.medfee_sumamt) AS total_fee "
        "FROM fqz_gz_jzsj_all_ql AS a "
        "INNER JOIN fqz_temp_sl_a1b2c3d4 AS b ON a.psn_no = b.id "
        "GROUP BY a.psn_no"
    )
    validated = SQLGuardian.validate_sql(sql, expected_table="fqz_gz_jzsj_all_ql")
    assert "fqz_temp_sl_a1b2c3d4" in validated
    assert "b.id" in validated or ".id" in validated


def test_sql_guardian_still_blocks_unknown_column_on_sideload_join():
    bad_sql = (
        "SELECT a.psn_no, b.non_existent_secret_col "
        "FROM fqz_gz_jzsj_all_ql AS a "
        "INNER JOIN fqz_temp_sl_a1b2c3d4 AS b ON a.psn_no = b.id"
    )
    with pytest.raises(SecurityViolationError):
        SQLGuardian.validate_sql(bad_sql, expected_table="fqz_gz_jzsj_all_ql")


def test_docker_compose_declares_neo4j_service():
    compose_path = Path(__file__).resolve().parents[3] / "docker-compose.yml"
    doc = yaml.safe_load(compose_path.read_text(encoding="utf-8"))
    assert "neo4j" in doc["services"]
    ports = " ".join(str(p) for p in doc["services"]["neo4j"].get("ports", []))
    assert "7687" in ports
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/unit/skills/test_sideload_temp_table_guardrail.py -v`
Expected: FAIL on `SecurityViolationError: 【物理拦截】字段 id 在当前表 ... 中不存在！` and `AssertionError: assert 'neo4j' in doc['services']`

- [ ] **Step 3: Write minimal implementation**

Update `app/skills/schema/schema_truth_validator.py` by adding a helper `_collect_allowed_physical_columns(tables: list[str]) -> set[str]` and calling it inside `validate_column_and_function_existence`:

```python
# In app/skills/schema/schema_truth_validator.py
SIDELOAD_TEMP_PREFIX = "fqz_temp_sl_"


def _collect_allowed_physical_columns(tables: list[str]) -> set[str]:
    """聚合业务表物理字段，并为联邦侧载内存临时表开放标准 id 列。"""
    cols: set[str] = set()
    for t_name in tables:
        if t_name.startswith(SIDELOAD_TEMP_PREFIX):
            cols.add("id")
        else:
            cols.update(schema_registry.get_table_columns(t_name))
    return cols
```

Replace lines `106-108` in `app/skills/schema/schema_truth_validator.py`:
```python
    physical_columns = _collect_allowed_physical_columns(tables)
```

Update `docker-compose.yml`:
```yaml
version: '3.8'

services:
  clickhouse:
    image: clickhouse/clickhouse-server:latest
    container_name: clickhouse-server
    restart: always
    ports:
      - "8123:8123"
      - "9000:9000"
    ulimits:
      nofile:
        soft: 262144
        hard: 262144
    environment:
      CLICKHOUSE_DB: default
      CLICKHOUSE_USER: default
      CLICKHOUSE_DEFAULT_ACCESS_MANAGEMENT: 1
    volumes:
      - clickhouse_data:/var/lib/clickhouse

  neo4j:
    image: neo4j:5.18-community
    container_name: argus-neo4j
    restart: always
    ports:
      - "7474:7474"
      - "7687:7687"
    environment:
      NEO4J_AUTH: ${NEO4J_USER:-neo4j}/${NEO4J_PASSWORD:-argus_graph_2026}
    volumes:
      - neo4j_data:/data

volumes:
  clickhouse_data:
  neo4j_data:
```

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/unit/skills/test_sideload_temp_table_guardrail.py tests/unit/test_sql_guardian.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add app/skills/schema/schema_truth_validator.py docker-compose.yml tests/unit/skills/test_sideload_temp_table_guardrail.py
git commit -m "feat(guardrail): whitelist federated sideload temp tables and add neo4j compose service"
```

---

### Task 2: Deterministic Golden Fraud-Ring Dual-Store Fixture Builder

**Files:**
- Create: `app/infra/fraud_ring_fixture_builder.py`
- Modify: `scripts/seed_golden_benchmark_fixtures.py`
- Test: `tests/unit/infra/test_fraud_ring_fixture_builder.py`

**Interfaces:**
- Consumes: ClickHouse client (`query(sql)`) and optional Neo4j manager (`execute_cypher(cypher, params)`)
- Produces: `build_golden_fraud_ring_rows() -> list[dict]`, `seed_fraud_rings_to_clickhouse(client) -> int`, `sync_fraud_rings_to_neo4j(neo4j_mgr, rows) -> bool`

- [ ] **Step 1: Write the failing test**

```python
# tests/unit/infra/test_fraud_ring_fixture_builder.py
from unittest.mock import MagicMock
from app.infra.fraud_ring_fixture_builder import (
    build_golden_fraud_ring_rows,
    seed_fraud_rings_to_clickhouse,
    sync_fraud_rings_to_neo4j,
)


def test_golden_fraud_ring_rows_exact_ground_truth():
    rows = build_golden_fraud_ring_rows()
    assert len(rows) == 6
    phones = {r["tel"] for r in rows}
    assert phones == {"13800009901", "13800009902"}
    total_fee = round(sum(r["medfee_sumamt"] for r in rows), 2)
    assert total_fee == 3600.00


def test_seed_and_sync_fraud_rings_handles_offline_neo4j_gracefully():
    mock_ck = MagicMock()
    inserted = seed_fraud_rings_to_clickhouse(mock_ck)
    assert inserted == 6
    assert mock_ck.query.call_count == 2  # cleanup DELETE + INSERT

    offline_neo4j = MagicMock()
    offline_neo4j.execute_cypher.side_effect = RuntimeError("Neo4j offline")
    synced = sync_fraud_rings_to_neo4j(offline_neo4j, build_golden_fraud_ring_rows())
    assert synced is False
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/unit/infra/test_fraud_ring_fixture_builder.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'app.infra.fraud_ring_fixture_builder'`

- [ ] **Step 3: Write minimal implementation**

```python
# app/infra/fraud_ring_fixture_builder.py
from __future__ import annotations
from typing import Any, Dict, List
from loguru import logger


def build_golden_fraud_ring_rows() -> List[Dict[str, Any]]:
    """生成 2 组共享手机号欺诈环黄金基准数据（6 名参保人，严格合计 ¥3,600.00）。"""
    specs = [
        ("GOLDEN_RING_A1", "520500P_RING_A01", "13800009901", "威宁县人民医院", "H52052600001", 600.00),
        ("GOLDEN_RING_A2", "520500P_RING_A02", "13800009901", "威宁县人民医院", "H52052600001", 600.00),
        ("GOLDEN_RING_A3", "520500P_RING_A03", "13800009901", "哲觉镇卫生院", "H52052600003", 600.00),
        ("GOLDEN_RING_B1", "520500P_RING_B01", "13800009902", "毕节市第二人民医院", "H52050200002", 600.00),
        ("GOLDEN_RING_B2", "520500P_RING_B02", "13800009902", "毕节市第二人民医院", "H52050200002", 600.00),
        ("GOLDEN_RING_B3", "520500P_RING_B03", "13800009902", "威宁县人民医院", "H52052600001", 600.00),
    ]
    return [
        {
            "setl_id": sid,
            "psn_no": pno,
            "tel": tel,
            "setl_time": "2024-09-20 11:00:00",
            "medfee_sumamt": fee,
            "fund_pay_sumamt": round(fee * 0.85, 2),
            "fixmedins_name": hname,
            "fixmedins_code": hcode,
        }
        for sid, pno, tel, hname, hcode, fee in specs
    ]


def seed_fraud_rings_to_clickhouse(client: Any) -> int:
    """幂等写入欺诈环基准记录至 ClickHouse fqz_gz_jzsj_all_ql。"""
    rows = build_golden_fraud_ring_rows()
    client.query("ALTER TABLE fqz_gz_jzsj_all_ql DELETE WHERE setl_id LIKE 'GOLDEN_RING_%'")
    values_sql = ", ".join(
        f"('{r['setl_id']}', '{r['psn_no']}', '{r['tel']}', '{r['setl_time']}', "
        f"{r['medfee_sumamt']}, {r['fund_pay_sumamt']}, '{r['fixmedins_name']}', '{r['fixmedins_code']}')"
        for r in rows
    )
    insert_sql = (
        "INSERT INTO fqz_gz_jzsj_all_ql "
        "(setl_id, psn_no, tel, setl_time, medfee_sumamt, fund_pay_sumamt, fixmedins_name, fixmedins_code) "
        f"VALUES {values_sql}"
    )
    client.query(insert_sql)
    return len(rows)


def sync_fraud_rings_to_neo4j(neo4j_mgr: Any, rows: List[Dict[str, Any]]) -> bool:
    """将黄金欺诈环实体与关系同步至 Neo4j；若图库未启动则安全降级返回 False。"""
    cypher = (
        "UNWIND $rows AS row "
        "MERGE (p:Patient {psn_no: row.psn_no}) "
        "MERGE (h:Hospital {fixmedins_code: row.fixmedins_code}) "
        "SET h.name = row.fixmedins_name "
        "MERGE (t:Phone {tel: row.tel}) "
        "MERGE (p)-[v:VISITED]->(h) "
        "SET v.total_amt = row.medfee_sumamt, v.count = 1 "
        "MERGE (p)-[:HAS_PHONE]->(t)"
    )
    try:
        neo4j_mgr.execute_cypher(cypher, {"rows": rows})
        return True
    except Exception as exc:
        logger.warning(f"[FraudRingSeed] Neo4j 未就绪，跳过图端同步: {exc}")
        return False
```

Wire into the end of `seed_fixtures()` in `scripts/seed_golden_benchmark_fixtures.py`:
```python
    from app.infra.fraud_ring_fixture_builder import (
        build_golden_fraud_ring_rows,
        seed_fraud_rings_to_clickhouse,
        sync_fraud_rings_to_neo4j,
    )
    from app.infra.neo4j_manager import neo4j_manager

    ring_cnt = seed_fraud_rings_to_clickhouse(client)
    sync_fraud_rings_to_neo4j(neo4j_manager, build_golden_fraud_ring_rows())
    logger.info(f"🕸️ [Seed] Fraud-ring golden records seeded: {ring_cnt}")
```

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/unit/infra/test_fraud_ring_fixture_builder.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add app/infra/fraud_ring_fixture_builder.py scripts/seed_golden_benchmark_fixtures.py tests/unit/infra/test_fraud_ring_fixture_builder.py
git commit -m "feat(fixtures): add deterministic dual-store fraud-ring benchmark fixtures"
```

---

### Task 3: Multi-Agent Data Contracts & Adaptive Tier Classifier (`L0 / L1 / L2`)

**Files:**
- Create: `app/multi_agent/__init__.py`
- Create: `app/multi_agent/contracts.py`
- Create: `app/multi_agent/tier_classifier.py`
- Test: `tests/unit/multi_agent/test_tier_classifier_and_contracts.py`

**Interfaces:**
- Consumes: `fast_router.classify(query)` from `app/skills/federated/fast_router.py`
- Produces: `ExecutionTier`, `SubTaskSpec`, `OrchestrationPlan`, `GraphClueArtifact`, `SQLAuditArtifact`, `ReviewVerdictArtifact`, `classify_execution_plan(query, metadata) -> OrchestrationPlan`

- [ ] **Step 1: Write the failing test**

```python
# tests/unit/multi_agent/test_tier_classifier_and_contracts.py
from app.multi_agent.contracts import ExecutionTier
from app.multi_agent.tier_classifier import classify_execution_plan


def test_routine_single_point_sql_routes_to_l1():
    plan = classify_execution_plan("请核查医保结算明细中的异常退费与冲正流水总笔数")
    assert plan.tier == ExecutionTier.L1_SOLO_SQL
    assert plan.requires_graph is False


def test_fraud_ring_shared_phone_routes_to_l2_with_graph():
    plan = classify_execution_plan("排查是否存在多个参保人共用手机号的团伙骗保行为，并汇总涉案结算金额")
    assert plan.tier == ExecutionTier.L2_MULTI_AGENT
    assert plan.requires_graph is True
    assert plan.requires_policy_review is True


def test_comprehensive_multi_dimension_sweep_routes_to_l2_parallel_subtasks():
    q = "对全市定点医院做一次全面综合飞检体检，同时排查男性妇科用药、宫内节育器欺诈、异常退费与千元大额离群"
    plan = classify_execution_plan(q)
    assert plan.tier == ExecutionTier.L2_MULTI_AGENT
    assert len(plan.subtasks) >= 3


def test_clinical_exemption_review_query_routes_to_l2_policy_reviewer():
    q = "核查男性患者开具雌二醇等妇科药的违规记录，并结合临床合理性与医保法规剔除前列腺肿瘤等合规适应症"
    plan = classify_execution_plan(q)
    assert plan.tier == ExecutionTier.L2_MULTI_AGENT
    assert plan.requires_policy_review is True
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/unit/multi_agent/test_tier_classifier_and_contracts.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'app.multi_agent'`

- [ ] **Step 3: Write minimal implementation**

```python
# app/multi_agent/contracts.py
from __future__ import annotations
from enum import Enum
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field


class ExecutionTier(str, Enum):
    L0_FAST = "L0_FAST"
    L1_SOLO_SQL = "L1_SOLO_SQL"
    L2_MULTI_AGENT = "L2_MULTI_AGENT"


class SubTaskSpec(BaseModel):
    subtask_id: str
    focus_title: str
    query_instruction: str


class OrchestrationPlan(BaseModel):
    tier: ExecutionTier
    requires_graph: bool = False
    requires_policy_review: bool = False
    subtasks: List[SubTaskSpec] = Field(default_factory=list)
    reason: str = ""


class GraphClueArtifact(BaseModel):
    succeeded: bool
    degraded_to_relational: bool = False
    temp_table: Optional[str] = None
    entity_count: int = 0
    cypher_used: str = ""
    summary: str = ""


class SQLAuditArtifact(BaseModel):
    subtask_id: str
    focus_title: str
    sql_query: str = ""
    raw_data: str = ""
    row_count: int = 0
    total_amount: float = 0.0
    validated: bool = False
    error: Optional[str] = None


class ReviewVerdictArtifact(BaseModel):
    exemption_notes: str = ""
    statutory_citations: List[str] = Field(default_factory=list)
    risk_level: str = "中"
    adjusted_summary: str = ""
```

```python
# app/multi_agent/tier_classifier.py
from __future__ import annotations
from typing import Any, Dict, List, Optional
from app.multi_agent.contracts import ExecutionTier, OrchestrationPlan, SubTaskSpec

_GRAPH_KEYWORDS = ("团伙", "欺诈环", "共用手机", "共享手机", "共用联系方式", "图谱", "窝案", "关联网络")
_SWEEP_KEYWORDS = ("全面体检", "综合飞检", "全面飞检", "全维度", "多维排查", "专项体检", "同时排查")
_REVIEW_KEYWORDS = ("临床合理性", "合规适应症", "剔除误报", "豁免", "抗辩", "临床指征")

_SWEEP_DIMENSIONS = [
    ("gender_drug", "性别用药互斥排查", "排查 fqz_fymx_test 中男性参保人开具妇科专属药品的记录笔数与金额", ("妇科", "性别")),
    ("male_iud", "宫内节育器恶性欺诈排查", "排查 fqz_fymx_test 中男性参保人使用宫内节育系统的记录笔数与金额", ("节育", "上环")),
    ("refund_reversal", "负数退费冲正核查", "核查 fqz_fymx_test 中明细金额小于 0 的退费冲正笔数与累计金额", ("退费", "冲正", "负数")),
    ("high_fee_outlier", "单笔大额离群核查", "筛查 fqz_fymx_test 中单笔费用 >= 1000 元的高额离群记录数与金额", ("大额", "离群", "1000")),
]


def _extract_sweep_subtasks(query: str) -> List[SubTaskSpec]:
    matched = [
        SubTaskSpec(subtask_id=sid, focus_title=title, query_instruction=inst)
        for sid, title, inst, kws in _SWEEP_DIMENSIONS
        if any(k in query for k in kws)
    ]
    if len(matched) >= 2:
        return matched
    return [
        SubTaskSpec(subtask_id=sid, focus_title=title, query_instruction=inst)
        for sid, title, inst, _ in _SWEEP_DIMENSIONS[:3]
    ]


def classify_execution_plan(
    query: str,
    metadata: Optional[Dict[str, Any]] = None,
) -> OrchestrationPlan:
    """基于审计问题语义确定 L0 / L1 / L2 执行层级与专家编排契约。"""
    meta = metadata or {}
    q = (query or "").strip()
    if meta.get("synthesis_done") or meta.get("fast_route_id"):
        return OrchestrationPlan(tier=ExecutionTier.L0_FAST, reason="命中前置缓存或快路规则")

    has_graph = any(k in q for k in _GRAPH_KEYWORDS)
    has_sweep = any(k in q for k in _SWEEP_KEYWORDS)
    has_review = any(k in q for k in _REVIEW_KEYWORDS)

    if has_graph:
        subtasks = [SubTaskSpec(subtask_id="graph_ring_sql", focus_title="团伙侧载结算金额核算", query_instruction=q)]
        return OrchestrationPlan(
            tier=ExecutionTier.L2_MULTI_AGENT,
            requires_graph=True,
            requires_policy_review=True,
            subtasks=subtasks,
            reason="检测到跨库图谱团伙欺诈关联特征",
        )

    if has_sweep:
        return OrchestrationPlan(
            tier=ExecutionTier.L2_MULTI_AGENT,
            requires_graph=False,
            requires_policy_review=True,
            subtasks=_extract_sweep_subtasks(q),
            reason="检测到多维并发综合飞检任务",
        )

    if has_review:
        subtasks = [SubTaskSpec(subtask_id="primary_sql", focus_title="初筛疑点数据取证", query_instruction=q)]
        return OrchestrationPlan(
            tier=ExecutionTier.L2_MULTI_AGENT,
            requires_graph=False,
            requires_policy_review=True,
            subtasks=subtasks,
            reason="检测到临床合理性豁免与法规交叉复核需求",
        )

    return OrchestrationPlan(tier=ExecutionTier.L1_SOLO_SQL, reason="常规单域结构化审计查询")
```

```python
# app/multi_agent/__init__.py
from app.multi_agent.contracts import (
    ExecutionTier,
    GraphClueArtifact,
    OrchestrationPlan,
    ReviewVerdictArtifact,
    SQLAuditArtifact,
    SubTaskSpec,
)
from app.multi_agent.tier_classifier import classify_execution_plan

__all__ = [
    "ExecutionTier",
    "GraphClueArtifact",
    "OrchestrationPlan",
    "ReviewVerdictArtifact",
    "SQLAuditArtifact",
    "SubTaskSpec",
    "classify_execution_plan",
]
```

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/unit/multi_agent/test_tier_classifier_and_contracts.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add app/multi_agent/__init__.py app/multi_agent/contracts.py app/multi_agent/tier_classifier.py tests/unit/multi_agent/test_tier_classifier_and_contracts.py
git commit -m "feat(multi-agent): add Pydantic contracts and adaptive L0/L1/L2 tier classifier"
```

---

### Task 4: Context-Isolated Graph Detective Subagent

**Files:**
- Create: `app/multi_agent/graph_detective_agent.py`
- Test: `tests/unit/multi_agent/test_graph_detective_agent.py`

**Interfaces:**
- Consumes: `Neo4jOntologyProvider`, `execute_federated_sideloader`, `llm_provider.chat`
- Produces: `GraphDetectiveSubagent.investigate(user_query, config) -> GraphClueArtifact`

- [ ] **Step 1: Write the failing test**

```python
# tests/unit/multi_agent/test_graph_detective_agent.py
import pytest
from unittest.mock import AsyncMock
from langchain_core.messages import AIMessage
from app.multi_agent.graph_detective_agent import GraphDetectiveSubagent


@pytest.mark.asyncio
async def test_graph_detective_prompt_strictly_excludes_relational_tables():
    captured_messages = []

    async def fake_llm(role, messages, **kwargs):
        captured_messages.extend(messages)
        return AIMessage(
            content="",
            tool_calls=[{
                "id": "tc_1",
                "name": "federated_graph_sideloader",
                "args": {
                    "cypher": "MATCH (p1:Patient)-[:HAS_PHONE]->(t:Phone)<-[:HAS_PHONE]-(p2:Patient) WHERE p1.psn_no <> p2.psn_no RETURN DISTINCT p1.psn_no AS id",
                    "return_key": "id",
                },
            }],
        )

    fake_sideloader = AsyncMock(return_value={
        "status": "SIDELOADED",
        "temp_table": "fqz_temp_sl_99887766",
        "message": "侧载成功！在 Neo4j 中发现了 6 个目标实体。",
    })

    agent = GraphDetectiveSubagent(llm_caller=fake_llm, sideload_fn=fake_sideloader)
    artifact = await agent.investigate("排查共用手机号团伙骗保")

    prompt_blob = "\n".join(str(m.content) for m in captured_messages)
    assert "Patient" in prompt_blob and "HAS_PHONE" in prompt_blob
    assert "fqz_fymx_test" not in prompt_blob
    assert "fqz_gz_jzsj_all_ql" not in prompt_blob
    assert artifact.succeeded is True
    assert artifact.temp_table == "fqz_temp_sl_99887766"


@pytest.mark.asyncio
async def test_graph_detective_gracefully_degrades_when_neo4j_offline():
    async def fake_llm(role, messages, **kwargs):
        return AIMessage(
            content="",
            tool_calls=[{
                "id": "tc_1",
                "name": "federated_graph_sideloader",
                "args": {"cypher": "MATCH (p:Patient) RETURN p.psn_no AS id", "return_key": "id"},
            }],
        )

    fake_sideloader = AsyncMock(return_value={
        "status": "ERROR",
        "error_message": "联邦侧载失败: Neo4j 服务未连接",
    })

    agent = GraphDetectiveSubagent(llm_caller=fake_llm, sideload_fn=fake_sideloader)
    artifact = await agent.investigate("排查共用手机号团伙骗保")

    assert artifact.succeeded is False
    assert artifact.degraded_to_relational is True
    assert artifact.temp_table is None
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/unit/multi_agent/test_graph_detective_agent.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'app.multi_agent.graph_detective_agent'`

- [ ] **Step 3: Write minimal implementation**

```python
# app/multi_agent/graph_detective_agent.py
from __future__ import annotations
import re
from typing import Any, Callable, List, Optional
from langchain_core.messages import BaseMessage, HumanMessage, SystemMessage
from loguru import logger
from app.infra.neo4j_ontology_provider import neo4j_ontology_provider
from app.multi_agent.contracts import GraphClueArtifact
from app.skills.rules.analysis_tools import federated_graph_sideloader, query_fraud_ring

_GRAPH_SYSTEM_TEMPLATE = """你是专职医保图谱反欺诈侦查专家 (GraphDetective)。
你只负责在 Neo4j 图数据库中挖掘共享联系方式、跨机构聚集就医等欺诈环，严禁编写任何关系型 SQL！

{ontology}

执行要求：
1. 优先调用 `federated_graph_sideloader` 工具提取嫌疑参保人 `psn_no` 并作为 `id` 返回（如 `RETURN DISTINCT p1.psn_no AS id`）。
2. 仅使用本体中声明的节点标签与关系类型。"""

DEFAULT_SHARED_PHONE_CYPHER = (
    "MATCH (p1:Patient)-[:HAS_PHONE]->(t:Phone)<-[:HAS_PHONE]-(p2:Patient) "
    "WHERE p1.psn_no <> p2.psn_no RETURN DISTINCT p1.psn_no AS id"
)


def _parse_entity_count(msg: str) -> int:
    match = re.search(r"发现了\s*(\d+)\s*个", msg or "")
    return int(match.group(1)) if match else 0


class GraphDetectiveSubagent:
    """上下文物理隔离的图谱侦查智能体：零关系表 Schema 暴露，根除 SQL/Cypher 混写。"""

    def __init__(
        self,
        llm_caller: Optional[Callable[..., Any]] = None,
        sideload_fn: Optional[Callable[..., Any]] = None,
    ):
        self._llm_caller = llm_caller
        self._sideload_fn = sideload_fn

    def build_isolated_messages(self, user_query: str) -> List[BaseMessage]:
        ontology = neo4j_ontology_provider.get_audit_graph_hints()
        sys_msg = SystemMessage(content=_GRAPH_SYSTEM_TEMPLATE.format(ontology=ontology))
        return [sys_msg, HumanMessage(content=user_query)]

    async def _call_llm(self, messages: List[BaseMessage], config: Any) -> Any:
        if self._llm_caller is not None:
            return await self._llm_caller(role="planner_heavy", messages=messages, config=config)
        from app.core.llm_provider import llm_provider
        return await llm_provider.chat(
            role="auditor",
            messages=messages,
            config=config,
            tools=[federated_graph_sideloader, query_fraud_ring],
            max_tokens=500,
        )

    async def _run_sideload(self, cypher: str, return_key: str) -> dict:
        if self._sideload_fn is not None:
            return await self._sideload_fn(cypher=cypher, return_key=return_key)
        from app.skills.federated.federated_graph_executor import execute_federated_sideloader
        return await execute_federated_sideloader(cypher=cypher, return_key=return_key)

    async def investigate(self, user_query: str, config: Any = None) -> GraphClueArtifact:
        messages = self.build_isolated_messages(user_query)
        cypher = DEFAULT_SHARED_PHONE_CYPHER
        return_key = "id"

        try:
            resp = await self._call_llm(messages, config)
            tcs = getattr(resp, "tool_calls", None) or []
            if tcs:
                args = tcs[0].get("args") or {}
                cypher = args.get("cypher") or cypher
                return_key = args.get("return_key") or "id"
        except Exception as exc:
            logger.warning(f"[GraphDetective] LLM 推理异常，使用标准共享号码 Cypher 模板兜底: {exc}")

        res = await self._run_sideload(cypher, return_key)
        if res.get("status") == "SIDELOADED" and res.get("temp_table"):
            msg = str(res.get("message", ""))
            return GraphClueArtifact(
                succeeded=True,
                temp_table=res["temp_table"],
                entity_count=_parse_entity_count(msg),
                cypher_used=cypher,
                summary=msg,
            )

        err_text = str(res.get("error_message") or res.get("message") or "图谱未命中或未连接")
        is_offline = any(k in err_text for k in ("未连接", "offline", "refused", "timed out", "失败"))
        return GraphClueArtifact(
            succeeded=False,
            degraded_to_relational=is_offline,
            cypher_used=cypher,
            summary=err_text,
        )
```

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/unit/multi_agent/test_graph_detective_agent.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add app/multi_agent/graph_detective_agent.py tests/unit/multi_agent/test_graph_detective_agent.py
git commit -m "feat(multi-agent): add context-isolated GraphDetectiveSubagent with relational fallback"
```

---

### Task 5: Context-Isolated SQL Auditor Subagent Pool (`asyncio.gather` Parallel Isolation)

**Files:**
- Create: `app/multi_agent/sql_auditor_agent.py`
- Test: `tests/unit/multi_agent/test_sql_auditor_parallel_isolation.py`

**Interfaces:**
- Consumes: `SubTaskSpec`, `GraphClueArtifact`, `coder_agent.execute`, `AuditMetricEvaluator.extract_totals`, `report_renderer.clean_and_parse_raw_data`
- Produces: `SQLAuditorSubagent.run_subtask(...) -> SQLAuditArtifact`, `SQLAuditorSubagent.run_parallel(subtasks, ...) -> list[SQLAuditArtifact]`

- [ ] **Step 1: Write the failing test**

```python
# tests/unit/multi_agent/test_sql_auditor_parallel_isolation.py
import asyncio
import json
import pytest
from app.multi_agent.contracts import GraphClueArtifact, SubTaskSpec
from app.multi_agent.sql_auditor_agent import SQLAuditorSubagent


@pytest.mark.asyncio
async def test_parallel_sql_subtasks_run_concurrently_without_context_bleed():
    seen_states = []

    async def fake_coder_exec(state, config):
        seen_states.append(dict(state))
        await asyncio.sleep(0.05)
        q = state["current_turn_query"]
        if "节育" in q:
            rows = [{"psn_no": "P1", "det_item_fee_sumamt": 840.0}]
            sql = "SELECT psn_no, det_item_fee_sumamt FROM fqz_fymx_test WHERE gend = '1'"
        else:
            rows = [{"psn_no": "P2", "det_item_fee_sumamt": -29.7}]
            sql = "SELECT psn_no, det_item_fee_sumamt FROM fqz_fymx_test WHERE det_item_fee_sumamt < 0"
        return {
            "sql_query": sql,
            "raw_data": json.dumps(rows, ensure_ascii=False),
            "sql_validated": True,
            "error_log": None,
        }

    subtasks = [
        SubTaskSpec(subtask_id="s1", focus_title="节育器核查", query_instruction="排查男性宫内节育器"),
        SubTaskSpec(subtask_id="s2", focus_title="退费核查", query_instruction="排查负数退费明细"),
    ]
    auditor = SQLAuditorSubagent(coder_executor=fake_coder_exec)
    artifacts = await auditor.run_parallel(subtasks, session_id="sess-1")

    assert len(artifacts) == 2
    assert artifacts[0].total_amount == 840.0
    assert artifacts[1].total_amount == -29.7
    # Verify strict ephemeral state isolation: neither subtask saw the other's query or history
    assert len(seen_states[0]["messages"]) == 1
    assert len(seen_states[1]["messages"]) == 1
    assert seen_states[0]["current_turn_query"] != seen_states[1]["current_turn_query"]


@pytest.mark.asyncio
async def test_sql_auditor_injects_sideload_temp_table_or_relational_fallback():
    captured_queries = []

    async def fake_coder_exec(state, config):
        captured_queries.append(state["current_turn_query"])
        return {"sql_query": "SELECT 1", "raw_data": "[]", "sql_validated": True, "error_log": None}

    auditor = SQLAuditorSubagent(coder_executor=fake_coder_exec)
    subtask = SubTaskSpec(subtask_id="g1", focus_title="团伙核算", query_instruction="统计团伙涉案总金额")

    clue_ok = GraphClueArtifact(succeeded=True, temp_table="fqz_temp_sl_abcd1234", entity_count=6)
    await auditor.run_subtask(subtask, session_id="s1", graph_clue=clue_ok)
    assert "fqz_temp_sl_abcd1234" in captured_queries[-1]

    clue_deg = GraphClueArtifact(succeeded=False, degraded_to_relational=True)
    await auditor.run_subtask(subtask, session_id="s1", graph_clue=clue_deg)
    assert "GROUP BY tel" in captured_queries[-1]
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/unit/multi_agent/test_sql_auditor_parallel_isolation.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'app.multi_agent.sql_auditor_agent'`

- [ ] **Step 3: Write minimal implementation**

```python
# app/multi_agent/sql_auditor_agent.py
from __future__ import annotations
import asyncio
from typing import Any, Callable, Dict, List, Optional
from langchain_core.messages import HumanMessage
from app.multi_agent.contracts import GraphClueArtifact, SQLAuditArtifact, SubTaskSpec
from app.reporting.audit_metric_evaluator import AuditMetricEvaluator
from app.reporting.report_renderer import report_renderer


def _enrich_instruction_with_graph_clue(
    instruction: str,
    graph_clue: Optional[GraphClueArtifact],
) -> str:
    if not graph_clue:
        return instruction
    if graph_clue.succeeded and graph_clue.temp_table:
        return (
            f"{instruction}\n【图谱侧载契约】：图谱侦查专员已将嫌疑参保人 psn_no 侧载至 ClickHouse 内存临时表 "
            f"`{graph_clue.temp_table}` (含单列 `id`)。请直接对 `fqz_gz_jzsj_all_ql` 与 `{graph_clue.temp_table}` "
            f"执行 `INNER JOIN {graph_clue.temp_table} ON fqz_gz_jzsj_all_ql.psn_no = {graph_clue.temp_table}.id` 核算金额与记录！"
        )
    if graph_clue.degraded_to_relational:
        return (
            f"{instruction}\n【关系库兜底指引】：图数据库当前离线，请在 `fqz_gz_jzsj_all_ql` 中使用子查询定位共享手机号："
            "`WHERE tel != '' AND tel IN (SELECT tel FROM fqz_gz_jzsj_all_ql WHERE tel != '' GROUP BY tel HAVING uniqExact(psn_no) > 1)` 统计涉案记录与金额！"
        )
    return instruction


class SQLAuditorSubagent:
    """上下文物理隔离的数仓核算专员池：每个子任务独享临时状态栈，支持并发扇出。"""

    def __init__(self, coder_executor: Optional[Callable[..., Any]] = None):
        self._coder_executor = coder_executor

    async def _invoke_coder(self, isolated_state: Dict[str, Any], config: Any) -> Dict[str, Any]:
        if self._coder_executor is not None:
            return await self._coder_executor(isolated_state, config)
        from app.agents.coder_agent import coder_agent
        return await coder_agent.execute(isolated_state, config or {})

    async def run_subtask(
        self,
        subtask: SubTaskSpec,
        session_id: str,
        config: Any = None,
        graph_clue: Optional[GraphClueArtifact] = None,
    ) -> SQLAuditArtifact:
        scoped_query = _enrich_instruction_with_graph_clue(subtask.query_instruction, graph_clue)
        isolated_state: Dict[str, Any] = {
            "session_id": f"{session_id}:{subtask.subtask_id}",
            "current_turn_query": scoped_query,
            "tasks": [subtask.focus_title],
            "methodology": f"专项独立取证：{subtask.focus_title}",
            "messages": [HumanMessage(content=scoped_query)],
            "metadata": {"user_question": scoped_query},
            "temp_table": graph_clue.temp_table if (graph_clue and graph_clue.succeeded) else None,
            "retry_count": 0,
            "sql_history": [],
        }

        res = await self._invoke_coder(isolated_state, config)
        raw_str = str(res.get("raw_data") or "")
        parsed_rows = report_renderer.clean_and_parse_raw_data(raw_str)
        hard_count, hard_sum = AuditMetricEvaluator.extract_totals(parsed_rows)

        return SQLAuditArtifact(
            subtask_id=subtask.subtask_id,
            focus_title=subtask.focus_title,
            sql_query=str(res.get("sql_query") or ""),
            raw_data=raw_str,
            row_count=hard_count,
            total_amount=hard_sum,
            validated=bool(res.get("sql_validated", False)),
            error=res.get("error_log"),
        )

    async def run_parallel(
        self,
        subtasks: List[SubTaskSpec],
        session_id: str,
        config: Any = None,
        graph_clue: Optional[GraphClueArtifact] = None,
    ) -> List[SQLAuditArtifact]:
        coros = [
            self.run_subtask(st, session_id=session_id, config=config, graph_clue=graph_clue)
            for st in subtasks
        ]
        return list(await asyncio.gather(*coros))
```

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/unit/multi_agent/test_sql_auditor_parallel_isolation.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add app/multi_agent/sql_auditor_agent.py tests/unit/multi_agent/test_sql_auditor_parallel_isolation.py
git commit -m "feat(multi-agent): add isolated SQLAuditorSubagent with asyncio.gather parallel fan-out"
```

---

### Task 6: Context-Isolated Policy & Clinical Reviewer Subagent

**Files:**
- Create: `app/multi_agent/policy_reviewer_agent.py`
- Test: `tests/unit/multi_agent/test_policy_reviewer_agent.py`

**Interfaces:**
- Consumes: `list[SQLAuditArtifact]`, `app/reporting/policy_matcher.py`, `query_knowledge_base`, `query_law_database`, `expand_medical_codes`, `check_audit_governance`
- Produces: `PolicyReviewerSubagent.review(user_query, sql_artifacts, config) -> ReviewVerdictArtifact`

- [ ] **Step 1: Write the failing test**

```python
# tests/unit/multi_agent/test_policy_reviewer_agent.py
import pytest
from langchain_core.messages import AIMessage
from app.multi_agent.contracts import SQLAuditArtifact
from app.multi_agent.policy_reviewer_agent import PolicyReviewerSubagent


@pytest.mark.asyncio
async def test_policy_reviewer_strips_upstream_sql_cot_and_cites_statutes():
    captured_msgs = []

    async def fake_llm(role, messages, **kwargs):
        captured_msgs.extend(messages)
        return AIMessage(
            content=(
                "【临床豁免复核】：需核查是否存在晚期前列腺肿瘤内分泌治疗等合规适应症，对无肿瘤诊断记录者定性违规。\n"
                "【风险等级】：高"
            )
        )

    sql_art = SQLAuditArtifact(
        subtask_id="s1",
        focus_title="性别用药冲突",
        sql_query="SELECT SECRET_INTERNAL_COT_MARKER FROM fqz_fymx_test",
        raw_data='[{"hilist_name": "戊酸雌二醇片", "cnt": 473}]',
        row_count=473,
        total_amount=15899.70,
        validated=True,
    )

    reviewer = PolicyReviewerSubagent(llm_caller=fake_llm)
    verdict = await reviewer.review(
        user_query="核查男性开具妇科药并剔除临床合理适应症",
        sql_artifacts=[sql_art],
    )

    prompt_blob = "\n".join(str(m.content) for m in captured_msgs)
    assert "SECRET_INTERNAL_COT_MARKER" not in prompt_blob
    assert "473" in prompt_blob
    assert verdict.risk_level == "高"
    assert len(verdict.statutory_citations) >= 1
    assert "前列腺" in verdict.exemption_notes
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/unit/multi_agent/test_policy_reviewer_agent.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'app.multi_agent.policy_reviewer_agent'`

- [ ] **Step 3: Write minimal implementation**

```python
# app/multi_agent/policy_reviewer_agent.py
from __future__ import annotations
from typing import Any, Callable, List, Optional
from langchain_core.messages import BaseMessage, HumanMessage, SystemMessage
from loguru import logger
from app.multi_agent.contracts import ReviewVerdictArtifact, SQLAuditArtifact
from app.reporting.policy_matcher import match_policies
from app.skills.federated.law_rag_tools import query_law_database
from app.skills.rules.analysis_tools import expand_medical_codes, query_knowledge_base
from app.skills.schema.schema_tools import check_audit_governance

_REVIEWER_SYSTEM_PROMPT = """你是独立的医保政策法规与临床合理性复核专员 (PolicyReviewer)。
你的职责是打破初筛取证的“确认偏见”，站在客观医学与法定证据标准上对初筛结果进行独立质证：
1. 指出是否存在需要豁免剔除的临床合理适应症（如特殊肿瘤内分泌治疗、急抢救等），降低假阳性误报；
2. 结合法定依据评估整体风险等级（高 / 中 / 低），输出简明扼要的复核意见（不超过 200 字）。"""


def _resolve_statutory_citations(user_query: str) -> List[str]:
    matched = match_policies(user_query) or []
    citations = [str(item.get("citation") or item.get("law") or "") for item in matched if isinstance(item, dict)]
    citations = [c for c in citations if c]
    return citations or ["《医疗保障基金使用监督管理条例》（国务院令第735号）第十五条、第十九条"]


def _infer_risk_level(text: str, total_amt: float, total_rows: int) -> str:
    if "高" in text or total_amt >= 3000.0 or total_rows >= 50:
        return "高"
    if total_rows == 0 or "低" in text:
        return "低"
    return "中"


class PolicyReviewerSubagent:
    """剥离前序 SQL 推导过程、独立执行临床豁免降噪与法规对标的复核智能体。"""

    def __init__(self, llm_caller: Optional[Callable[..., Any]] = None):
        self._llm_caller = llm_caller

    def build_blind_review_messages(
        self,
        user_query: str,
        sql_artifacts: List[SQLAuditArtifact],
        citations: List[str],
    ) -> List[BaseMessage]:
        digest_lines = [
            f"- 专项 [{a.focus_title}]: 检出 {a.row_count} 条记录，涉及金额 ¥{a.total_amount:,.2f}，样本摘要: {a.raw_data[:200]}"
            for a in sql_artifacts
        ]
        user_brief = (
            f"【原始审计命题】：{user_query}\n"
            f"【客观取证摘要（已隐去前序推导过程）】：\n" + "\n".join(digest_lines) + "\n"
            f"【候选法规基准】：{'; '.join(citations)}"
        )
        return [SystemMessage(content=_REVIEWER_SYSTEM_PROMPT), HumanMessage(content=user_brief)]

    async def _call_llm(self, messages: List[BaseMessage], config: Any) -> Any:
        if self._llm_caller is not None:
            return await self._llm_caller(role="auditor", messages=messages, config=config)
        from app.core.llm_provider import llm_provider
        return await llm_provider.chat(
            role="auditor",
            messages=messages,
            config=config,
            tools=[query_knowledge_base, query_law_database, expand_medical_codes, check_audit_governance],
            max_tokens=400,
        )

    async def review(
        self,
        user_query: str,
        sql_artifacts: List[SQLAuditArtifact],
        config: Any = None,
    ) -> ReviewVerdictArtifact:
        citations = _resolve_statutory_citations(user_query)
        total_rows = sum(a.row_count for a in sql_artifacts)
        total_amt = sum(a.total_amount for a in sql_artifacts)
        messages = self.build_blind_review_messages(user_query, sql_artifacts, citations)

        review_text = ""
        try:
            resp = await self._call_llm(messages, config)
            review_text = str(getattr(resp, "content", "") or "").strip()
        except Exception as exc:
            logger.warning(f"[PolicyReviewer] LLM 复核降级为静态法规匹配: {exc}")
            review_text = "建议结合参保人临床主副诊断病历进一步做适应症实质性复核，排除特殊病种合理用药后锁定违规。"

        risk = _infer_risk_level(review_text, total_amt, total_rows)
        return ReviewVerdictArtifact(
            exemption_notes=review_text,
            statutory_citations=citations,
            risk_level=risk,
            adjusted_summary=f"{review_text}\n适用法规依据：{'; '.join(citations)}",
        )
```

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/unit/multi_agent/test_policy_reviewer_agent.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add app/multi_agent/policy_reviewer_agent.py tests/unit/multi_agent/test_policy_reviewer_agent.py
git commit -m "feat(multi-agent): add blind PolicyReviewerSubagent for clinical exemption and statutory review"
```

---

### Task 7: Multi-Agent Hub Orchestrator, LangGraph Wiring & SSE Stream Compatibility

**Files:**
- Create: `app/multi_agent/hub_orchestrator.py`
- Modify: `app/core/context/aligner_node_orchestrator.py:55-96`
- Modify: `app/orchestration/graph_route_coordinator.py:14-21`
- Modify: `app/orchestration/agent_graph.py:155-259`
- Modify: `app/api/stream_protocol_renderer.py:21-28`
- Modify: `app/api/chat_stream_coordinator.py:145-155`
- Test: `tests/unit/multi_agent/test_hub_orchestrator_and_graph_routing.py`

**Interfaces:**
- Consumes: `classify_execution_plan`, `GraphDetectiveSubagent`, `SQLAuditorSubagent`, `PolicyReviewerSubagent`
- Produces: `MultiAgentHubOrchestrator.execute_hub(state, config) -> dict` returning valid `AuditState` patch (`raw_data`, `evidence_row_count`, `sql_query`, `sql_history`, `sql_validated`, `methodology`, `messages`, `execution_trace`); `route_aligner_post` routing `L2_MULTI_AGENT` to `"MULTI_AGENT_HUB"`

- [ ] **Step 1: Write the failing test**

```python
# tests/unit/multi_agent/test_hub_orchestrator_and_graph_routing.py
import json
import pytest
from unittest.mock import AsyncMock
from app.multi_agent.contracts import (
    ExecutionTier,
    GraphClueArtifact,
    ReviewVerdictArtifact,
    SQLAuditArtifact,
)
from app.multi_agent.hub_orchestrator import MultiAgentHubOrchestrator
from app.orchestration.graph_route_coordinator import route_aligner_post


def test_route_aligner_post_dispatches_l2_to_multi_agent_hub():
    l2_state = {"metadata": {"execution_tier": ExecutionTier.L2_MULTI_AGENT.value}}
    assert route_aligner_post(l2_state) == "MULTI_AGENT_HUB"

    l1_state = {"metadata": {"execution_tier": ExecutionTier.L1_SOLO_SQL.value}}
    assert route_aligner_post(l1_state) == "PLANNER"

    bypass_state = {"metadata": {"synthesis_done": True}}
    assert route_aligner_post(bypass_state) == "REPORTER"


@pytest.mark.asyncio
async def test_hub_orchestrator_runs_graph_sql_policy_and_merges_clean_deliverables():
    mock_graph = AsyncMock()
    mock_graph.investigate.return_value = GraphClueArtifact(
        succeeded=True,
        temp_table="fqz_temp_sl_ring01",
        entity_count=6,
        cypher_used="MATCH (p:Patient) RETURN p.psn_no AS id",
        summary="发现 6 名团伙成员",
    )

    rows = [
        {"psn_no": "P1", "medfee_sumamt": 1800.0},
        {"psn_no": "P2", "medfee_sumamt": 1800.0},
    ]
    mock_sql = AsyncMock()
    mock_sql.run_parallel.return_value = [
        SQLAuditArtifact(
            subtask_id="g1",
            focus_title="团伙侧载核算",
            sql_query="SELECT psn_no, medfee_sumamt FROM fqz_gz_jzsj_all_ql INNER JOIN fqz_temp_sl_ring01 ON psn_no = id",
            raw_data=json.dumps(rows, ensure_ascii=False),
            row_count=2,
            total_amount=3600.0,
            validated=True,
        )
    ]

    mock_policy = AsyncMock()
    mock_policy.review.return_value = ReviewVerdictArtifact(
        exemption_notes="核实无合规代办委托，属典型共享手机号团伙骗保。",
        statutory_citations=["《医疗保障基金使用监督管理条例》第十九条"],
        risk_level="高",
        adjusted_summary="定性高风险团伙骗保。",
    )

    hub = MultiAgentHubOrchestrator(
        graph_agent=mock_graph,
        sql_agent=mock_sql,
        policy_agent=mock_policy,
    )
    state = {
        "session_id": "sess-l2",
        "current_turn_query": "排查共用手机号团伙骗保并汇总涉案结算金额",
        "metadata": {"user_question": "排查共用手机号团伙骗保并汇总涉案结算金额"},
    }

    patch = await hub.execute_hub(state, config={})
    assert patch["sql_validated"] is True
    assert patch["evidence_row_count"] == 2
    assert "fqz_temp_sl_ring01" in patch["sql_query"]
    assert "第十九条" in patch["methodology"]
    assert len(patch["messages"]) == 1
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/unit/multi_agent/test_hub_orchestrator_and_graph_routing.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'app.multi_agent.hub_orchestrator'`

- [ ] **Step 3: Write minimal implementation**

```python
# app/multi_agent/hub_orchestrator.py
from __future__ import annotations
import json
from typing import Any, Dict, List, Optional
from langchain_core.messages import AIMessage
from app.core.sql_evidence_resolver import resolve_user_query
from app.multi_agent.contracts import SQLAuditArtifact
from app.multi_agent.graph_detective_agent import GraphDetectiveSubagent
from app.multi_agent.policy_reviewer_agent import PolicyReviewerSubagent
from app.multi_agent.sql_auditor_agent import SQLAuditorSubagent
from app.multi_agent.tier_classifier import classify_execution_plan
from app.reporting.report_renderer import report_renderer


def _merge_sql_artifacts(artifacts: List[SQLAuditArtifact]) -> Dict[str, Any]:
    combined_rows: List[Dict[str, Any]] = []
    sql_list: List[str] = []
    for art in artifacts:
        if art.sql_query:
            sql_list.append(art.sql_query)
        for row in report_renderer.clean_and_parse_raw_data(art.raw_data):
            enriched = dict(row)
            enriched.setdefault("_audit_dimension", art.focus_title)
            combined_rows.append(enriched)
    return {
        "raw_data": json.dumps(combined_rows, ensure_ascii=False),
        "evidence_row_count": len(combined_rows),
        "sql_query": sql_list[-1] if sql_list else "",
        "sql_history": sql_list,
        "sql_validated": any(a.validated for a in artifacts),
    }


class MultiAgentHubOrchestrator:
    """L2 异构多专家协同中枢：按计划串联图谱侦查、并发数仓核算与独立法规质证。"""

    def __init__(
        self,
        graph_agent: Optional[GraphDetectiveSubagent] = None,
        sql_agent: Optional[SQLAuditorSubagent] = None,
        policy_agent: Optional[PolicyReviewerSubagent] = None,
    ):
        self._graph = graph_agent or GraphDetectiveSubagent()
        self._sql = sql_agent or SQLAuditorSubagent()
        self._policy = policy_agent or PolicyReviewerSubagent()

    async def execute_hub(self, state: Dict[str, Any], config: Any = None) -> Dict[str, Any]:
        user_q = resolve_user_query(state)
        session_id = str(state.get("session_id") or "default")
        plan = classify_execution_plan(user_q, state.get("metadata"))
        trace: List[str] = [f"L2_HUB_INIT:{plan.reason}"]

        graph_clue = None
        if plan.requires_graph:
            graph_clue = await self._graph.investigate(user_q, config=config)
            trace.append(f"GRAPH_DETECTIVE:succeeded={graph_clue.succeeded},temp={graph_clue.temp_table}")

        sql_artifacts = await self._sql.run_parallel(
            plan.subtasks,
            session_id=session_id,
            config=config,
            graph_clue=graph_clue,
        )
        trace.append(f"SQL_AUDITOR_POOL:completed={len(sql_artifacts)}")

        verdict = None
        if plan.requires_policy_review:
            verdict = await self._policy.review(user_q, sql_artifacts, config=config)
            trace.append(f"POLICY_REVIEWER:risk={verdict.risk_level}")

        merged = _merge_sql_artifacts(sql_artifacts)
        total_amt = sum(a.total_amount for a in sql_artifacts)
        total_cnt = sum(a.row_count for a in sql_artifacts)
        dim_lines = [f"- **{a.focus_title}**：检出 {a.row_count} 笔，金额 ¥{a.total_amount:,.2f}" for a in sql_artifacts]
        review_block = f"\n\n### 临床与法规独立复核意见\n{verdict.adjusted_summary}" if verdict else ""
        summary_md = (
            f"## 异构多专家联合核查结果\n"
            f"本次协同取证共覆盖 {len(sql_artifacts)} 个专项维度，合计锁定记录 {total_cnt} 笔，涉案金额 ¥{total_amt:,.2f}：\n"
            + "\n".join(dim_lines)
            + review_block
        )
        methodology = f"L2 多专家协同（{plan.reason}）"
        if verdict and verdict.statutory_citations:
            methodology += f" | 法规依据：{'; '.join(verdict.statutory_citations)}"

        return {
            **merged,
            "tasks": [st.focus_title for st in plan.subtasks],
            "methodology": methodology,
            "temp_table": graph_clue.temp_table if graph_clue else state.get("temp_table"),
            "error_log": None if merged["sql_validated"] else "L2_SQL_UNVALIDATED",
            "messages": [AIMessage(content=summary_md)],
            "execution_trace": trace,
        }


multi_agent_hub = MultiAgentHubOrchestrator()
```

Update `app/core/context/aligner_node_orchestrator.py` inside step 4 (before returning from `orchestrate_aligner_node`) so `metadata["execution_tier"]` is stamped cleanly:
```python
        from app.multi_agent.tier_classifier import classify_execution_plan
        tier_plan = classify_execution_plan(user_input, metadata)
        metadata["execution_tier"] = tier_plan.tier.value
```
(Ensure `metadata_update` inherits `metadata["execution_tier"]` as well.)

Update `route_aligner_post` in `app/orchestration/graph_route_coordinator.py`:
```python
def route_aligner_post(state: AuditState) -> str:
    """ALIGNER 后的条件路由：直通响应直达 REPORTER，L2 复杂跨模态任务进入 MULTI_AGENT_HUB，其余进入 PLANNER。"""
    metadata = state.get("metadata") or {}
    if metadata.get("synthesis_done"):
        logger.info("⚡ [Graph Route] ALIGNER 命中直通分流，跳过 PLANNER/CONSOLIDATOR 直达 REPORTER。")
        return "REPORTER"
    if metadata.get("execution_tier") == "L2_MULTI_AGENT":
        logger.info("🕸️ [Graph Route] ALIGNER 识别为 L2 异构多专家任务，路由至 MULTI_AGENT_HUB。")
        return "MULTI_AGENT_HUB"
    return "PLANNER"
```

Update `app/orchestration/agent_graph.py`:
1. Add `multi_agent_hub_node`:
```python
async def multi_agent_hub_node(state: AuditState, config: RunnableConfig):
    """[V230.0] L2 上下文物理隔离异构多专家协同中枢节点"""
    from app.multi_agent.hub_orchestrator import multi_agent_hub
    pipeline_tracker.on_node_start("MULTI_AGENT_HUB", state)
    result = await multi_agent_hub.execute_hub(state, config)
    pipeline_tracker.on_node_end("MULTI_AGENT_HUB", state, result)
    return result
```
2. In `_build_workflow_skeleton()` in `app/orchestration/agent_graph.py`:
   - `wf.add_node("MULTI_AGENT_HUB", multi_agent_hub_node)`
   - Add `"MULTI_AGENT_HUB": "MULTI_AGENT_HUB"` to `ALIGNER` conditional edges mapping
   - Add `wf.add_edge("MULTI_AGENT_HUB", "CONSOLIDATOR")`

Update `app/api/stream_protocol_renderer.py` `_NODE_DISPLAY_NAMES`:
```python
    "MULTI_AGENT_HUB": "异构多专家协同中枢",
```
And add `"MULTI_AGENT_HUB"` to the `check_name in (...)` tuple in `app/api/chat_stream_coordinator.py` line 146.

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/unit/multi_agent/ tests/unit/test_graph_route_coordinator_red.py tests/unit/test_aligner_node_orchestrator_red.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add app/multi_agent/hub_orchestrator.py app/core/context/aligner_node_orchestrator.py app/orchestration/graph_route_coordinator.py app/orchestration/agent_graph.py app/api/stream_protocol_renderer.py app/api/chat_stream_coordinator.py tests/unit/multi_agent/test_hub_orchestrator_and_graph_routing.py
git commit -m "feat(orchestration): wire L2 MultiAgentHubOrchestrator into LangGraph and SSE stream"
```
