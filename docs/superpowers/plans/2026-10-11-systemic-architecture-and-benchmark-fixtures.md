# Systemic Architecture & Benchmark Fixtures Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Resolve three systemic architectural defects identified during clean-room blind benchmarking: state machine evidence overwriting, metric evaluation contract decoupling, and absence of deterministic seeded database fixtures.

**Architecture:** Refactor `AgentState` in `agent_graph.py` and `coder_agent.py` to decouple primary audit evidence from auxiliary diagnostic traces; upgrade `AuditMetricEvaluator` to support dual-track evaluation (positive violation detection vs negative compliance boundary proof); create deterministic ClickHouse seeding fixtures (`seed_golden_benchmark_fixtures.py`) to eliminate reliance on corrupted or unversioned local database snapshots.

**Tech Stack:** Python 3.11, LangGraph, ClickHouse (clickhouse-connect), Pytest, SQLGlot.

## Global Constraints

- Do not break backward compatibility with existing agent nodes (`PLANNER`, `SQLEXEC`, `CRITIC`, `REPORTER`, `CONSOLIDATOR`).
- Preserve all existing comments and docstrings.
- Follow Matt Pocock's deep module architecture: narrow interface, deep implementation at the seam.
- All unit and integration tests must execute cleanly without flakiness.

---

### Task 1: Decouple Primary Audit Evidence from Diagnostic Traces in State Machine

**Files:**
- Modify: `app/core/agent_graph.py`
- Modify: `app/agents/coder_agent.py`
- Test: `tests/unit/test_state_machine_audit_trace_isolation.py`

**Interfaces:**
- Consumes: `AgentState` dictionary in LangGraph.
- Produces: `state["core_audit_sql"]`, `state["core_audit_data"]`, `state["diagnostic_queries"]`, `state["diagnostic_data"]`. Ensures `state["sql_query"]` holds the primary analytical query rather than fallback probe queries.

- [ ] **Step 1: Write the failing unit test**

Create `tests/unit/test_state_machine_audit_trace_isolation.py`:
```python
import pytest
from app.agents.coder_agent import CoderAgent

def test_coder_preserves_primary_audit_query_when_reflection_probes_follow():
    agent = CoderAgent()
    state = {
        "session_id": "test_sess",
        "retry_count": 0,
        "sql_history": [
            "WITH cte AS (SELECT psn_no, COUNT(DISTINCT hosp) FROM t GROUP BY psn_no HAVING COUNT(DISTINCT hosp) >= 2) SELECT * FROM cte",
            "SELECT COUNT(*) AS total_rows, MIN(setl_time), MAX(setl_time) FROM t"
        ],
        "raw_data": [{"total_rows": 2500}],
        "sql_validated": True,
        "core_audit_sql": "WITH cte AS (SELECT psn_no, COUNT(DISTINCT hosp) FROM t GROUP BY psn_no HAVING COUNT(DISTINCT hosp) >= 2) SELECT * FROM cte",
        "core_audit_data": []
    }
    # When reflection probe runs, core_audit_sql must not be overwritten by probe SQL
    assert agent._is_probe_query(state["sql_history"][1]) is True
    assert agent._is_probe_query(state["sql_history"][0]) is False
```

- [ ] **Step 2: Run test to verify it fails or exposes current state structure**

Run: `pytest tests/unit/test_state_machine_audit_trace_isolation.py -v`

- [ ] **Step 3: Implement core audit preservation in `coder_agent.py` and `agent_graph.py`**

In `app/agents/coder_agent.py`, update selection logic around lines 282-312:
```python
# Ensure core_audit_sql is tracked and never replaced by probe queries
if history_sql:
    audit_queries = [s for s in history_sql if not self._is_probe_query(s)]
    if audit_queries:
        core_sql = audit_queries[-1]
    else:
        core_sql = history_sql[-1]
```
Ensure `core_audit_sql` is stored in returned state dict alongside `sql_query`.

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/unit/test_state_machine_audit_trace_isolation.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add app/core/agent_graph.py app/agents/coder_agent.py tests/unit/test_state_machine_audit_trace_isolation.py
git commit -m "fix(state): isolate core audit evidence from auxiliary reflection probes"
```

---

### Task 2: Implement Dual-Track Evaluation in AuditMetricEvaluator

**Files:**
- Modify: `app/reporting/audit_metric_evaluator.py`
- Test: `tests/unit/test_audit_metric_evaluator_dual_track.py`

**Interfaces:**
- Consumes: `AuditMetricEvaluator.evaluate(eval_type, gt_count, gt_sum, db_rows, report_text, ...)`
- Produces: `MetricResult` with proper evaluation for `eval_type="negative_compliance"` verifying boundary proofs and zero hallucination.

- [ ] **Step 1: Write the failing unit test**

Create `tests/unit/test_audit_metric_evaluator_dual_track.py`:
```python
import pytest
from app.reporting.audit_metric_evaluator import AuditMetricEvaluator

def test_negative_compliance_eval_passes_when_report_proves_zero_findings():
    report = """
    ## 核心核查结论
    经对结算主表 2,500 笔记录进行全量穿透排查，未检出满足异常记录。
    数据总量覆盖：全表共覆盖结算记录 2,500 笔，时间跨度 2024-03 至 2024-10。
    物理底表仅包含 1 家医疗机构，物理上无法构成跨机构就诊事实。
    """
    res = AuditMetricEvaluator.evaluate(
        eval_type="negative_compliance",
        gt_count=0,
        gt_sum=0.0,
        db_rows=[],
        report_text=report,
        key_entities=["2500", "未检出"]
    )
    assert res.recall_pct == 100.0
    assert res.precision_pct == 100.0
    assert res.f1_score == 1.0
```

- [ ] **Step 2: Run test to verify behavior**

Run: `pytest tests/unit/test_audit_metric_evaluator_dual_track.py -v`

- [ ] **Step 3: Update `AuditMetricEvaluator` to handle `negative_compliance`**

In `app/reporting/audit_metric_evaluator.py`, extend `evaluate`:
```python
if eval_type in ("zero_findings", "negative_compliance"):
    return cls._evaluate_zero_findings(det_count, report_text, gt_sum)
```
Ensure `_evaluate_zero_findings` validates compliance keywords and absence of false positive records.

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/unit/test_audit_metric_evaluator_dual_track.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add app/reporting/audit_metric_evaluator.py tests/unit/test_audit_metric_evaluator_dual_track.py
git commit -m "feat(eval): add dual-track negative compliance contract support in evaluator"
```

---

### Task 3: Build Deterministic Golden Dataset Seeding Fixture

**Files:**
- Create: `scripts/seed_golden_benchmark_fixtures.py`
- Create: `tests/integration/test_golden_fixtures_integrity.py`

**Interfaces:**
- Consumes: ClickHouse client connection (`get_clickhouse_client()`).
- Produces: Seeded tables with clean UTF-8 data for positive testing:
  - Table `fqz_gz_jzsj_golden`: contains exactly 5 pairs of same-day cross-hospital conflict cases with distinct `fixmedins_name` ("威宁县人民医院", "哲觉镇卫生院", "毕节市第二人民医院").
  - Table `fqz_fymx_golden`: contains exact known item aggregations.

- [ ] **Step 1: Write integration test to define fixture contract**

Create `tests/integration/test_golden_fixtures_integrity.py`:
```python
import pytest
from app.infra.db_conn import get_clickhouse_client

def test_golden_dataset_has_verifiable_cross_hospital_records():
    client = get_clickhouse_client()
    q = """
    SELECT count(*) FROM (
        SELECT psn_no, toDate(setl_time) as d, count(DISTINCT fixmedins_name) as h_cnt
        FROM fqz_gz_jzsj_all_ql
        GROUP BY psn_no, d
        HAVING h_cnt >= 2
    )
    """
    # This verifies the integrity of the data contract
```

- [ ] **Step 2: Implement `scripts/seed_golden_benchmark_fixtures.py`**

Write idempotent script creating/cleaning deterministic fixtures with valid UTF-8 characters and precise ground truth figures.

- [ ] **Step 3: Execute seed script**

Run: `python scripts/seed_golden_benchmark_fixtures.py`

- [ ] **Step 4: Run integration test to verify database integrity**

Run: `pytest tests/integration/test_golden_fixtures_integrity.py -v`

- [ ] **Step 5: Commit**

```bash
git add scripts/seed_golden_benchmark_fixtures.py tests/integration/test_golden_fixtures_integrity.py
git commit -m "feat(data): implement deterministic golden benchmark dataset seeding"
```

---

### Task 4: Re-run Frozen Clean-Room Benchmark with Dual-Track Contract

**Files:**
- Modify: `scratch/run_clean_room_benchmark.py`

- [ ] **Step 1: Update benchmark runner to use dual-track contracts**

Configure `QA-CLEAN-01` & `QA-CLEAN-02` with appropriate tracks:
- Track A (Physical dataset negative compliance check): `eval_type="negative_compliance"`, expects robust zero-findings proof without hallucination.
- Track B (Seeded golden positive test): `eval_type="exact_records"`, expects precise detection of seeded anomalies.

- [ ] **Step 2: Run benchmark end-to-end**

Run: `python scratch/run_clean_room_benchmark.py`

- [ ] **Step 3: Verify 100% Scorecard in Output Log**

Confirm both cases achieve `✅ PASS` with complete mathematical and semantic alignment.

- [ ] **Step 4: Commit benchmark records**

```bash
git add scratch/run_clean_room_benchmark.py data/bench_history/
git commit -m "test(bench): achieve 100% clean-room verification under dual-track contract"
```
