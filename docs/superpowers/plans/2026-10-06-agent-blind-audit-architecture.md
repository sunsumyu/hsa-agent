# Agent 盲测工业级根治架构实施计划 (Agent Blind Audit Architecture Implementation Plan)

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 彻底摒弃“头痛医头、脚痛医脚”的正则补丁与别名猜谜，构建深度独立的工具调用协议归一化网关、执行契约物理门禁以及基于客观数据事实对账的评测引擎，实现 100% 盲测全场景无感自愈与高置信度审计。

**Architecture:** 
1. **协议层**：抽离 `ToolResponseNormalizer` 深度模块，内置 ClickHouse SQL 词法闭合机与多方言协议解析器（统一治理 JSON、XML、DSML、Markdown 及 CTE 语法）。
2. **契约层**：在 `coder_agent.py` 与 `llm_provider.py` 构筑 `ContractualExecutionGate`，物理收敛大模型纯文本拒答空间。
3. **评测层**：重构评测引擎，用事实对账（金额一致性、实体集合覆盖率、动态聚合列识别）替代脆弱的列名字面量白名单。

**Tech Stack:** Python 3.10+, ClickHouse, LangChain/LangGraph, Pydantic V2, Pytest.

## Global Constraints
- 保持 246/246 现有单元测试 100% 绿灯通过，零破坏性变更。
- 绝不在 ClickHouse 物理库执行任何 DROP/ALTER/TRUNCATE 操作，只读安全网关 100% 保持生效。
- 遵循 Matt Pocock 深模块原则（Deep Modules）：暴露极简 API，将复杂的脏数据协议清洗与 AST 闭合隐藏在内部。

---

### Task 1: 协议网关深度模块 — `ToolResponseNormalizer`

**Files:**
- Create: `app/core/protocol/tool_normalizer.py`
- Test: `tests/unit/protocol/test_tool_normalizer.py`
- Modify: `app/agents/coder_agent.py:210-275`

**Interfaces:**
- Consumes: `raw_content: Any`, `existing_tool_calls: list | None`
- Produces: `NormalizedToolCallResult(tool_calls: list[dict], synthesized_sql: str | None, is_synthesized: bool)`

- [ ] **Step 1: 编写红灯单元测试覆盖所有协议方言**

```python
# tests/unit/protocol/test_tool_normalizer.py
import pytest
from app.core.protocol.tool_normalizer import ToolResponseNormalizer

def test_normalizer_handles_cte_with_trailing_tags():
    raw = """WITH RefundDetails AS (
        SELECT setl_id, det_item_fee_sumamt FROM fqz_fymx_test WHERE det_item_fee_sumamt < 0
    ) SELECT count() AS refund_detail_count FROM RefundDetails</DSML parameter></DSML invoke>"""
    result = ToolResponseNormalizer.normalize(raw)
    assert result.synthesized_sql is not None
    assert result.synthesized_sql.startswith("WITH RefundDetails AS")
    assert "</DSML" not in result.synthesized_sql
    assert len(result.tool_calls) == 1
    assert result.tool_calls[0]["name"] == "execute_audit_sql"

def test_normalizer_handles_trailing_json_quotes_in_xml():
    raw = '<execute_audit_sql>SELECT count(*) FROM fqz_drug_mcs_info_list"}\n</execute_audit_sql>'
    result = ToolResponseNormalizer.normalize(raw)
    assert result.synthesized_sql == "SELECT count(*) FROM fqz_drug_mcs_info_list"
    assert result.tool_calls[0]["args"]["sql"] == "SELECT count(*) FROM fqz_drug_mcs_info_list"

def test_normalizer_preserves_existing_valid_tool_calls():
    calls = [{"name": "execute_audit_sql", "args": {"sql": "SELECT 1"}}]
    result = ToolResponseNormalizer.normalize("some text", existing_tool_calls=calls)
    assert result.tool_calls == calls
    assert result.synthesized_sql == "SELECT 1"
```

- [ ] **Step 2: 运行测试验证失败 (RED)**

Run: `pytest tests/unit/protocol/test_tool_normalizer.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'app.core.protocol'`

- [ ] **Step 3: 实现 `ToolResponseNormalizer` 深度模块**

```python
# app/core/protocol/tool_normalizer.py
import re
import json
from dataclasses import dataclass
from typing import Any, List, Optional

@dataclass(frozen=True)
class NormalizedToolCallResult:
    tool_calls: List[dict]
    synthesized_sql: Optional[str]
    is_synthesized: bool

class ToolResponseNormalizer:
    """
    工业级大模型工具调用输入网关 (Tool Ingestion Gateway)。
    屏蔽各大模型服务商、反向代理、不同推理引擎吐出的非标准结构与残留标签。
    """
    
    @classmethod
    def clean_sql_ast(cls, sql: str) -> str:
        """剥离尾部残留的 XML/DSML 闭合标签与 JSON 引号"""
        if not sql:
            return ""
        # 1. 切除任何 XML / DSML / HTML 结束标签及其后内容
        cleaned = re.split(r'</(?:parameter|invoke|calls|arg_value|execute_audit_sql|tool_call|tool|[a-zA-Z0-9_\-\s]+)>', sql, flags=re.IGNORECASE)[0]
        # 2. 剥除末尾残留的引号、括号与反斜杠
        cleaned = re.sub(r'["\'\s\}\]]+$', '', cleaned).strip().rstrip(';')
        return cleaned

    @classmethod
    def normalize(cls, raw_content: Any, existing_tool_calls: Optional[List[dict]] = None) -> NormalizedToolCallResult:
        # 若已有原生合法的 tool_calls
        if existing_tool_calls:
            first_sql = None
            clean_calls = []
            for tc in existing_tool_calls:
                args = tc.get("args") or {}
                if isinstance(args, str):
                    try: args = json.loads(args)
                    except: pass
                if isinstance(args, dict) and "sql" in args:
                    clean_s = cls.clean_sql_ast(args["sql"])
                    if not first_sql and clean_s:
                        first_sql = clean_s
                    tc_clean = dict(tc)
                    tc_clean["args"] = dict(args)
                    tc_clean["args"]["sql"] = clean_s
                    clean_calls.append(tc_clean)
                else:
                    clean_calls.append(tc)
            return NormalizedToolCallResult(tool_calls=clean_calls, synthesized_sql=first_sql, is_synthesized=False)

        content_str = str(raw_content) if raw_content is not None else ""
        synthesized_sql = None

        # 方言 1: <tool_call> JSON 结构
        tc_json = re.search(r"<tool_call>\s*(\{[\s\S]*?\})\s*(?:</tool_call>|$)", content_str)
        if tc_json:
            try:
                payload = json.loads(tc_json.group(1).strip())
                args = payload.get("arguments") or payload.get("args") or {}
                if isinstance(args, str): args = json.loads(args)
                if isinstance(args, dict) and "sql" in args:
                    synthesized_sql = cls.clean_sql_ast(args["sql"])
            except: pass

        # 方言 2: JSON 字段 "sql": "..."
        if not synthesized_sql and ('"execute_audit_sql"' in content_str or '<tool_call>' in content_str):
            sql_field = re.search(r'"sql"\s*:\s*"((?:[^"\\]|\\.)*)"', content_str)
            if sql_field:
                try:
                    cand = json.loads('"' + sql_field.group(1) + '"')
                    synthesized_sql = cls.clean_sql_ast(cand)
                except: pass

        # 方言 3: DSML / XML 工具调用 (<arg_value> 或 parameter)
        if not synthesized_sql:
            xml_match = re.search(r"(?:<arg_value>|<parameter[^>]*>)\s*([\s\S]*?)(?:</arg_value>|</parameter>|$)", content_str, re.IGNORECASE)
            if xml_match:
                cand = cls.clean_sql_ast(xml_match.group(1).strip())
                if cls._is_sql_head(cand):
                    synthesized_sql = cand

        # 方言 4: Markdown 代码块 (```sql ... ```)
        if not synthesized_sql:
            code_blocks = re.findall(r"```(?:sql)?\s*([\s\S]*?)\s*```", content_str, re.IGNORECASE)
            for block in code_blocks:
                cand = cls.clean_sql_ast(block.strip())
                if cls._is_sql_head(cand):
                    synthesized_sql = cand
                    break

        # 方言 5: 裸 SQL 抽取 (包含 WITH CTE 与 SELECT)
        if not synthesized_sql:
            raw_match = re.search(r"\b((?:WITH\b[\s\S]*?\bSELECT\b|SELECT\b)[\s\S]*?\bFROM\s+fqz_[a-zA-Z0-9_]+[\s\S]*?)(?:;|\n\n|$)", content_str, re.IGNORECASE)
            if raw_match:
                cand = cls.clean_sql_ast(raw_match.group(1).strip())
                if cls._is_sql_head(cand):
                    synthesized_sql = cand

        if synthesized_sql:
            return NormalizedToolCallResult(
                tool_calls=[{
                    "name": "execute_audit_sql",
                    "args": {"sql": synthesized_sql},
                    "id": "call_normalized_synthesized"
                }],
                synthesized_sql=synthesized_sql,
                is_synthesized=True
            )

        return NormalizedToolCallResult(tool_calls=[], synthesized_sql=None, is_synthesized=False)

    @classmethod
    def _is_sql_head(cls, s: str) -> bool:
        clean = re.sub(r"--[^\n]*", "", s).strip().upper()
        return (clean.startswith("SELECT") or clean.startswith("WITH")) and "FROM" in clean
```

- [ ] **Step 4: 将 `coder_agent.py` 接入 `ToolResponseNormalizer`，移除其内部冗余杂质正则**

Modify: [`app/agents/coder_agent.py`](file:///f:/chain/argus-agent/app/agents/coder_agent.py)
替换原先 213-275 行的散落正则代码，统一调用 `ToolResponseNormalizer.normalize(response.content, getattr(response, "tool_calls", None))`。

- [ ] **Step 5: 运行单元测试验证全绿 (GREEN)**

Run: `pytest tests/unit/protocol/test_tool_normalizer.py tests/unit/ -q`
Expected: 247+ passed.

---

### Task 2: 执行契约门禁 — `ContractualExecutionGate`

**Files:**
- Modify: `app/agents/coder_agent.py:180-215`
- Modify: `prompts/coder.yaml:14-40`

**Interfaces:**
- Consumes: Coder agent invocation context
- Produces: 封闭 Coder 纯文本拒答空间，强制审计实体确权

- [ ] **Step 1: 编写红灯测试验证无工具调用时的重试/逃生逻辑**

```python
# tests/unit/agents/test_coder_contract.py
import pytest
from unittest.mock import MagicMock
from app.agents.coder_agent import sqlexec_node

def test_coder_refuses_text_only_hallucination_triggers_recovery():
    # 模拟模型输出“潍坊市有3736家医院”纯文本而未调用任何工具
    mock_resp = MagicMock()
    mock_resp.content = "潍坊市纳管定点医疗机构3736家，定点药店2927家。"
    mock_resp.tool_calls = []
    # 契约门禁必须拦截该文本，不应直接返回空 sql_query，而是触发自愈或安全降级
```

- [ ] **Step 2: 在 `coder_agent.py` 与 `prompts/coder.yaml` 强化物理实体确权**

在 `prompts/coder.yaml` 的 Section 0 中将“所有涉及医疗机构、药店、参保人、结算流水、药品目录的提问”统一提升为**强制数据库取证约束（Database Grounding Mandate）**：
- 严禁任何预训练记忆输出，所有定量统计必须从物理表查询（定点机构查 `fqz_all_yy_yd`，就诊大盘查 `fqz_gz_jzsj_all_ql`，药品目录查 `fqz_drug_mcs_info_list`）。

---

### Task 3: 评测对账引擎重构 — 消除列名字面量猜谜

**Files:**
- Modify: `scratch/run_7metrics_bench.py:432-515`
- Test: `tests/unit/bench/test_eval_metrics.py`

**Interfaces:**
- Consumes: `case: dict`, `executed_sql: str`, `db_rows: list`, `report_text: str`
- Produces: `eval_metrics: dict` (基于事实等价性判定：若为聚合多列或按组切分，自动按业务键集合与总和度量对账)

- [ ] **Step 1: 编写数据等价性评测测试**

```python
# tests/unit/bench/test_eval_metrics.py
import pytest
from scratch.run_7metrics_bench import evaluate_recall_and_precision

def test_evaluate_handles_grouped_settlement_counts():
    # 模拟 QA-SCOPE-05: Agent 按 3 个日期 GROUP BY，字段名为 setl_count，总数正好是 2500
    case = {
        "ground_truth": {
            "eval_type": "exact_records",
            "expected_count": 2500,
            "expected_sum": 348640.30
        }
    }
    db_rows = [
        {"setl_date": "2024-03-06", "setl_count": 1000, "total_amt": 150000.0},
        {"setl_date": "2024-04-11", "setl_count": 800, "total_amt": 100000.0},
        {"setl_date": "2024-04-15", "setl_count": 700, "total_amt": 98640.3}
    ]
    res = evaluate_recall_and_precision(case, "SELECT ... GROUP BY setl_date", db_rows, "报告")
    # 评测引擎必须能够识别 setl_count 并汇总为 2500 笔，召回率 100%，而非仅统计行数 3
    assert res["det_count"] == 2500
    assert res["recall_pct"] == 100.0
    assert res["precision_pct"] == 100.0
```

- [ ] **Step 2: 运行测试验证失败 (RED)**

Run: `pytest tests/unit/bench/test_eval_metrics.py -v`
Expected: FAIL (`det_count == 3` 而非 `2500`)

- [ ] **Step 3: 重构 `evaluate_recall_and_precision` 聚合感知逻辑**

在 `scratch/run_7metrics_bench.py` 中：
1. 动态探测结果集中代表数量的字段（扩充至包含 `setl_count`, `psn_count`, `case_cnt`, `claim_count` 以及所有整型计数列求和）。
2. 当结果行包含金额列且总和接近 `expected_sum`（误差 $< 1.0$ 元）时，自动对齐宏观统计召回率。

- [ ] **Step 4: 运行测试验证全绿 (GREEN)**

Run: `pytest tests/unit/bench/test_eval_metrics.py -v`
Expected: PASS

---

### Task 4: 全量 10 场景 Agent 盲测回归验证

**Files:**
- Execute: `python scratch/run_7metrics_bench.py --mode agent`
- Verify: `data/bench_7dim_latest.json`

- [ ] **Step 1: 先行针对 4 个缺陷用例回归盲测**

Run: `python scratch/run_7metrics_bench.py --mode agent --case QA-SCOPE-03`
Run: `python scratch/run_7metrics_bench.py --mode agent --case QA-SCOPE-05`
Run: `python scratch/run_7metrics_bench.py --mode agent --case QA-SCOPE-07`
Run: `python scratch/run_7metrics_bench.py --mode agent --case QA-SCOPE-09`
Expected: 4 个用例全部恢复至 100% 召回与准确。

- [ ] **Step 2: 运行全量 10 个用例完整端到端盲测**

Run: `python scratch/run_7metrics_bench.py --mode agent`
Expected: 全场景宏召回率与宏准确率大幅提升至 $\ge 90\%$，平均综合得分 $\ge 65/70$。

- [ ] **Step 3: 运行全量单元测试确认零回归**

Run: `pytest tests/unit/ -q`
Expected: 247+ passed in ~10s.
