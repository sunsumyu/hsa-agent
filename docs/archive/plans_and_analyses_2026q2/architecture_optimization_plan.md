# 企业级 Agent 架构优化方案 - QA-CUST-27 语义偏离问题修复计划

> 版本：V1.0 | 日期：2026-06-20 | 状态：规划阶段（未实施）

---

## 一、问题根因深度分析

### 1.1 语义理解偏差（核心问题）

**问题描述：**
用户提问"单次结算金额排名最高的异常案件"，意图是获取 TOP N 排序结果（ORDER BY medfee_sumamt DESC LIMIT 100）。

**Planner Agent 实际理解：**
将"排名最高"误解为"阈值筛选+统计频次"，生成了 GROUP BY medfee_sumamt 的聚合逻辑。

**根因定位：**

| 层级 | 问题点 | 影响范围 |
|------|--------|----------|
| Prompt 设计 | 未明确区分"排名类查询"与"阈值筛选类查询"的语义边界 | 所有涉及排序/聚合的审计问题 |
| 阈值策略配置 | `statistical_preference_mapping` 中定义了 TOP_N 规则，但未注入到 Planner Prompt | 动态阈值决策链路断裂 |
| 意图重写层 | Funnel 的 `rewrite_intent` 将"排名最高"映射为 `DYNAMIC_QUANTILE_99`，而非 `RANKING_NO_THRESHOLD` | Phase 1 基线计算被错误触发 |

**传导链路：**

```
用户问题："单次结算金额排名最高的异常案件"
    ↓
Funnel.rewrite_intent() → statistical_strategy = "DYNAMIC_QUANTILE_99"
    ↓                         (错误映射：排名 ≠ 分位数)
Planner Agent → METHODOLOGY 定义"先计算基线，后筛异常"
    ↓                         (方法论偏差)
Coder Agent → GROUP BY medfee_sumamt 的聚合 SQL
    ↓                         (SQL 语义错误)
Reporter → 输出"按金额分组的频次统计"，而非"金额最大的案件清单"
    ↓
Judge → 事后评分失败（GROUND-TRUTH FAIL）
```

### 1.2 历史便签误导效应

**问题证据：**
`coder_agent.py` 第 254-256 行显示：
```python
schema_hint = "【已启用 GSSC 统一上下文引擎..."
experiences_combined = "【已启用 GSSC 统一上下文引擎...相关的向量专家经验与外部结构化审计便签线索..."
```

**根因分析：**

| 组件 | 问题 | 影响 |
|------|------|------|
| ContextBuilder | 历史便签按向量相似度召回，未考虑"问题类型匹配度" | 错误的 SQL 模式被复用 |
| RAG 检索 | 相似度 >= 0.85 即采纳（funnel.py 第 279 行），缺乏语义一致性二次校验 | 低相关度高相似度的便签污染上下文 |
| Memory Hub | 无"便签有效性衰减"机制，过期或错误的便签永久有效 | 历史错误持续传播 |

### 1.3 缺少实时校验机制

**当前架构缺陷：**

```
现有流程（单链路，无校验）：
Planner → Aligner → Coder → SQLEXEC → [QualityGate] → Reporter → Judge
                                     ↑
                                  仅事后拦截
```

**缺失的校验点：**

| 位置 | 应有校验 | 当前状态 |
|------|----------|----------|
| Planner → Aligner | 意图-方法论一致性校验 | 无 |
| Aligner → Coder | 阈值策略-问题类型匹配校验 | 无 |
| Coder 执行前 | SQL 语义预检查（GROUP BY 字段合理性） | 仅在 `_run_quality_gates` 做事后校验 |
| SQLEXEC 后 | 结果集-意图匹配度校验 | 仅在 `booster.detect_anomalous_consistency` 做数值异常检测 |

**关键代码证据：**

`gates.py` 第 103-124 行的 `should_trigger_critic` 仅在以下情况触发：
1. 存在显式 `error_log`
2. 响应信心值 < 0.5

但对于"语义正确但逻辑错误"的情况（如 SQL 执行成功但结果不符合用户意图），不会触发 Critic。

---

## 二、架构设计（分层解耦）

### 2.1 整体架构图

```
┌─────────────────────────────────────────────────────────────────────────┐
│                         企业级审计智能体架构 V2.0                          │
├─────────────────────────────────────────────────────────────────────────┤
│  Layer 4: 可观测性层 (Observability)                                     │
│  ├─ Decision Logger: 记录每步决策链、阈值选择、便签引用                     │
│  ├─ Trace Aggregator: 全链路追踪、性能指标、异常告警                        │
│  └─ Audit Trail: 意图理解偏差回溯、修正历史、SLA 监控                      │
├─────────────────────────────────────────────────────────────────────────┤
│  Layer 3: 执行控制层 (Execution Control)                              │
│  ├─ Orchestrator: 多节点协调、重试策略、熔断降级                            │
│  ├─ Critic: 多维度自愈（意图偏差、SQL 逻辑、结果一致性）                     │
│  └─ Human Gateway: 高风险拦截、人工审批、反馈注入                          │
├─────────────────────────────────────────────────────────────────────────┤
│  Layer 2: 语义校验层 (Semantic Validation)                             │
│  ├─ Intent Validator: 用户意图-方法论一致性校验                            │
│  ├─ SQL Semantics Checker: GROUP BY 字段合理性、聚合函数匹配度             │
│  ├─ Result Intent Matcher: 结果集字段-用户意图匹配度                       │
│  └─ History Context Filter: 便签相关性二次校验、衰减机制                   │
├─────────────────────────────────────────────────────────────────────────┤
│  Layer 1: 意图理解层 (Intent Understanding)                                 │
│  ├─ Query Classifier: 问题类型分类（RANKING/AGGREGATION/THRESHOLD/...）    │
│  ├─ Threshold Decision Engine: 动态阈值策略决策 [已存在，需增强]            │
│  ├─ Intent Rewriter: 专业术语翻译、医学常识扩展 [已存在]                    │
│  └─ Context Assembler: 上下文组装（Schema + 便签 + 本体）                  │
└─────────────────────────────────────────────────────────────────────────┘
```

### 2.2 各层职责详述

#### Layer 1: 意图理解层

**新增组件：Query Classifier**

```python
class QueryClassifier:
    """问题类型分类器"""

    PATTERNS = {
        "RANKING": ["排名", "最高", "前几", "TOP", "从高到低", "排序"],
        "AGGREGATION": ["汇总", "总计", "合计", "一共", "累计"],
        "THRESHOLD_FILTER": ["大于", "超过", "高于", "异常", "大额"],
        "COUNT_BASED": ["多少", "几个", "数量", "频次"],
        "COMPARISON": ["相比", "对比", "高于", "低于"]
    }

    def classify(self, query: str) -> QueryType:
        """
        返回问题类型，决定后续处理路径：
        - RANKING: 直接排序，无需阈值计算
        - THRESHOLD_FILTER: 需要阈值策略引擎介入
        - AGGREGATION: 需要 GROUP BY，但要校验聚合维度
        """
```

**增强：Threshold Decision Engine**

在现有 `threshold_matrix.yaml` 基础上，增加：

```yaml
query_type_routing:
  RANKING:
    bypass_threshold: true          # 排名类查询跳过阈值计算
    sql_pattern: "ORDER BY {metric} DESC LIMIT {limit}"
    allowed_group_by: []            # 排名类查询禁止 GROUP BY

  THRESHOLD_FILTER:
    require_threshold: true
    allow_dynamic_quantile: true

  AGGREGATION:
    require_group_by_validation: true
    group_by_field_whitelist: ["psn_no", "fixmedins_code", "setl_id"]
    # 金额字段禁止作为 GROUP BY 维度
    group_by_field_blacklist: ["medfee_sumamt", "fund_pay_sumamt"]
```

#### Layer 2: 语义校验层（新增）

**核心机制：Intent Validator**

```python
class IntentValidator:
    """意图-方法论一致性校验器"""

    def validate_alignment(
        self,
        original_query: str,
        query_type: QueryType,
        methodology: str,
        threshold_decision: Dict
    ) -> ValidationResult:
        """
        校验点：
        1. 方法论是否匹配问题类型（RANKING 类不应有"先计算基线"）
        2. 阈值策略是否正确（药店场景不应有固定阈值）
        3. SQL 模式是否合规（排名类不应有 GROUP BY 金额字段）
        """
```

**核心机制：SQL Semantics Checker**

```python
class SQLSemanticsChecker:
    """SQL 语义预检查（执行前拦截）"""

    def check_group_by_validity(self, sql: str, query_type: QueryType) -> ValidationResult:
        """
        规则：
        1. 如果 query_type == RANKING，禁止 GROUP BY 聚合
        2. 金额字段禁止作为 GROUP BY 维度（除非明确要求金额分段统计）
        3. GROUP BY 字段数不应超过 SELECT 非聚合字段数
        """

    def check_aggregation_function(self, sql: str, methodology: str) -> ValidationResult:
        """
        规则：
        1. 如果方法论提到"单次结算"，GROUP BY 应包含 setl_id
        2. 如果方法论提到"按患者汇总"，应使用 SUM() 而非 COUNT()
        """
```

**核心机制：History Context Filter**

```python
class HistoryContextFilter:
    """历史便签智能过滤"""

    def filter_relevant_notes(
        self,
        notes: List[Note],
        current_query: str,
        query_type: QueryType
    ) -> List[Note]:
        """
        过滤规则：
        1. 问题类型不匹配的便签降权（如排名类问题不引用阈值类便签）
        2. 时间衰减：超过 30 天的便签权重 * 0.5
        3. 准确率衰减：历史纠正次数 > 3 的便签标记为"低可信度"
        """
```

#### Layer 3: 执行控制层

**增强：Critic Agent**

现有 `reflection_agent.py` 仅处理"显式错误"和"低信心值"情况，需增强：

```python
class EnhancedCriticAgent:
    """多维度自愈诊断"""

    async def reflect(self, state: Dict, config: Any) -> Dict:
        # 1. 原有逻辑：错误日志诊断
        if state.get("error_log"):
            return await self._diagnose_error(state)

        # 2. 新增：意图偏差诊断
        intent_drift = await self._detect_intent_drift(state)
        if intent_drift:
            return await self._correct_intent_drift(state, intent_drift)

        # 3. 新增：结果一致性诊断
        result_mismatch = await self._check_result_intent_match(state)
        if result_mismatch:
            return await self._correct_sql_logic(state, result_mismatch)

        # 4. 新增：SQL 语义诊断
        sql_issues = await self._audit_sql_semantics(state)
        if sql_issues:
            return await self._fix_sql_issues(state, sql_issues)
```

**新增：Orchestrator**

```python
class AuditOrchestrator:
    """多节点协调器"""

    async def execute_with_validation(
        self,
        state: AuditState,
        config: RunnableConfig
    ) -> AuditState:
        """
        执行流程（带校验点）：

        1. Intent Understanding → Query Classification
           ↓
        2. [Gate 1] Intent Validation
           ↓ (失败 → Intent Rewriter → 重试)
        3. Threshold Decision
           ↓
        4. Planner Agent
           ↓
        5. [Gate 2] Methodology Validation
           ↓ (失败 → Critic → Planner 重试)
        6. Coder Agent → SQL Generation
           ↓
        7. [Gate 3] SQL Semantics Check
           ↓ (失败 → SQL Fixer → Coder 重试)
        8. SQL Execution
           ↓
        9. [Gate 4] Result Intent Matching
           ↓ (失败 → Critic → Step 3 重试)
        10. Reporter
        """
```

#### Layer 4: 可观测性层

**新增：Decision Logger**

```python
class DecisionLogger:
    """决策链路记录"""

    def log_intent_understanding(self, event: IntentEvent):
        """
        记录：
        - 原始问题
        - Query Type 分类结果
        - Threshold Decision 结果
        - 引用的便签 ID 列表
        - Prompt 关键参数
        """

    def log_validation_result(self, event: ValidationEvent):
        """
        记录：
        - 校验类型（意图/SQL/结果）
        - 校验结果（通过/失败/警告）
        - 失败原因
        - 修正动作
        """
```

---

## 三、核心机制设计

### 3.1 语义一致性检查机制

**设计目标：** 确保每一步的输出与用户原始意图保持一致。

**检查点位置：**

| 检查点 | 输入 | 输出 | 失败处理 |
|--------|------|------|----------|
| Gate 1: Intent Validation | 用户问题 + Query Type | 校验结果 | 提示 Intent Rewriter 重写 |
| Gate 2: Methodology Validation | 方法论 + Query Type | 校验结果 | 触发 Critic 修正 Planner |
| Gate 3: SQL Semantics | SQL + 方法论 | 校验结果 | 触发 SQL Fixer 修正 Coder |
| Gate 4: Result Matching | 结果集 + 用户意图 | 匹配度 | 触发 Critic 全链路回溯 |

**核心规则集：**

| 规则ID | 触发条件 | 校验逻辑 | 错误提示 |
|--------|----------|----------|----------|
| `RANKING_NO_GROUPBY` | query_type == RANKING | SQL 中无 GROUP BY | "排名类查询禁止使用 GROUP BY" |
| `THRESHOLD_MATCH_BUSINESS` | query_type == THRESHOLD_FILTER | 阈值策略与业务场景匹配 | "阈值策略与业务场景不匹配" |
| `AGGREGATION_DIMENSION_VALID` | query_type == AGGREGATION | GROUP BY 字段不在黑名单 | "聚合维度包含禁止字段（金额字段）" |
| `SINGLE_SETTLEMENT_HAS_SETL_ID` | methodology 包含"单次结算" | GROUP BY 包含 setl_id | "方法论提到'单次结算'，应使用 setl_id 作为分组键" |

### 3.2 历史上下文智能过滤机制

**设计目标：** 避免错误便签污染当前上下文。

**过滤规则权重表：**

| 过滤维度 | 权重系数 | 说明 |
|----------|----------|------|
| 问题类型匹配度 | 0.3 或 1.0 | 不匹配降权 70%，匹配保持原权重 |
| 时间衰减 | 0.5 或 0.2 | 超过 30 天降权 50%，超过 90 天降权 80% |
| 准确率衰减 | 0.1 | 历史纠正次数 > 3 的便签标记低可信度 |
| 向量相似度 | 原值 | 保持原有的向量检索相似度 |
| 业务场景匹配 | 0.5 | 业务类型不匹配时降权 |

**综合得分公式：**
```
final_score = base_similarity × type_match × time_decay × accuracy_decay × business_match
```

**阈值设置：**
- 只有 `final_score > 0.5` 的便签才会被引用
- Top-K 限制：最多引用 5 条历史便签

### 3.3 阈值动态注入机制

**设计目标：** 确保 Threshold Decision Engine 的决策能正确注入到各节点。

**当前问题：**
- `funnel.py` 已注入 `threshold_decision` 到 `alignment_report`
- 但 Planner Agent 的 Prompt 未明确引用 `threshold_decision.strategy`
- Coder Agent 的 `threshold_context_hint` 未区分 RANKING 类型

**注入策略：**

| 查询类型 | 注入内容 | 示例 |
|----------|----------|------|
| RANKING | 跳过阈值计算提示 | "排名类查询，直接 ORDER BY + LIMIT，禁止 GROUP BY" |
| DYNAMIC_QUANTILE | 基线 SQL + 分位数信息 | "策略: DYNAMIC_QUANTILE_99，基线SQL: SELECT ..., 必须先计算阈值" |
| HARD_THRESHOLD | 固定阈值值 | "固定阈值: 10000 元，直接 WHERE > 10000" |

### 3.4 SQL 校验与修复机制

**设计目标：** 在 SQL 执行前拦截语义错误，自动修复常见问题。

**SQL 错误类型定义：**

| 错误类型 | 严重级别 | 检测规则 | 自动修复策略 |
|----------|----------|----------|--------------|
| `INVALID_GROUPBY` | ERROR | 金额字段在 GROUP BY 中 | 移除金额字段，改为 SELECT SUM(金额) |
| `RANKING_WITH_GROUPBY` | ERROR | RANKING 类型有 GROUP BY | 移除 GROUP BY，添加 ORDER BY |
| `MISSING_AGGREGATION` | WARNING | GROUP BY 存在但无聚合函数 | 提示添加 SUM()/COUNT() |
| `METHODOLOGY_MISMATCH` | WARNING | 方法论与 SQL 不匹配 | 提示人工确认聚合粒度 |

### 3.5 多轮修正流程设计

**修正流程图：**

```
┌─────────────────────────────────────────────────────────────────────┐
│                       多轮修正流程                                    │
├─────────────────────────────────────────────────────────────────────┤
│  ┌──────────┐    ┌──────────┐    ┌──────────┐    ┌──────────┐     │
│  │ Planner  │───→│ Gate 1   │───→│  Coder   │───→│ Gate 2   │     │
│  │          │    │ Validate │    │          │    │ SQL Check│     │
│  └────┬─────┘    └────┬─────┘    └────┬─────┘    └────┬─────┘     │
│       │               │               │               │           │
│       │               │ Failed        │               │ Failed    │
│       │               ↓               │               ↓           │
│       │         ┌──────────┐          │         ┌──────────┐     │
│       │         │ Intent   │          │         │ SQL      │     │
│       │         │ Rewriter │          │         │ Fixer    │     │
│       │         └────┬─────┘          │         └────┬─────┘     │
│       │              │                │               │           │
│       │              │ Retry (max 2)  │               │ Retry     │
│       └──────────────┘                │               │ (max 1)   │
│                                       │               │           │
│                                       ↓               ↓           │
│                                 ┌──────────┐    ┌──────────┐     │
│                                 │ SQLEXEC   │←───│ Fixed SQL│     │
│                                 └────┬─────┘    └──────────┘     │
│                                      │                             │
│                                      ↓                             │
│                                 ┌──────────┐                      │
│                                 │ Gate 3   │                      │
│                                 │ Result   │                      │
│                                 │ Matching │                      │
│                                 └────┬─────┘                      │
│                                      │                             │
│                                      │ Failed                      │
│                                      ↓                             │
│                                 ┌──────────┐                      │
│                                 │ Critic   │                      │
│                                 │ Agent    │                      │
│                                 └────┬─────┘                      │
│                                      │                             │
│                                      │ Retry (max 2)               │
│                                      ↓                             │
│                                 ┌──────────┐                      │
│                                 │ Return   │                      │
│                                 │ to Step 1│                      │
│                                 └──────────┘                      │
└─────────────────────────────────────────────────────────────────────┘
```

**修正策略配置：**

```yaml
correction_policies:
  intent_mismatch:
    max_retries: 2
    strategy: "REWRITE_INTENT"
    fallback: "HUMAN_APPROVAL"

  sql_semantic_error:
    max_retries: 1
    strategy: "AUTO_FIX_THEN_RERUN"
    fallback: "CRITIC_DIAGNOSIS"

  result_intent_mismatch:
    max_retries: 2
    strategy: "FULL_CHAIN_RETRY"
    fallback: "ESCAPE_HATCH"

escape_hatch:
  trigger_after: 3  # 3 次修正失败后触发
  action: "GENERATE_LIMITED_REPORT"
  report_template: |
    ⚠️ [受限审计报告]
    经过 {retry_count} 次尝试，系统无法生成完全符合预期的审计结果。

    原始问题: {original_question}
    执行的 SQL: {sql_query}
    实际结果: {raw_data}

    受限原因: {limitation_reason}

    建议: 请人工复核审计逻辑，或提供更明确的问题描述。
```

---

## 四、执行链路重构示例

### 4.1 优化后的完整流程

**输入：** "单次结算金额排名最高的异常案件"

**Step 1: Query Classification**
```json
{
  "query_type": "RANKING",
  "confidence": 0.95,
  "matched_keywords": ["排名", "最高"],
  "routing_decision": {
    "bypass_threshold": true,
    "sql_pattern": "ORDER BY medfee_sumamt DESC LIMIT 100",
    "forbidden_operations": ["GROUP BY", "HAVING"]
  }
}
```

**Step 2: Threshold Decision (Bypass)**
```json
{
  "strategy": "RANKING_NO_THRESHOLD",
  "reason": "排名类查询不需要阈值计算，直接排序",
  "hard_threshold": null,
  "quantile": null
}
```

**Step 3: Planner Agent (with Gate 1)**

输出 METHODOLOGY：
```markdown
### METHODOLOGY
本次审计旨在识别单次结算中金额最高的异常案件。
- 判定口径: 按 medfee_sumamt 降序排序，取前 100 条记录
- 证据字段: psn_no (患者编号), fixmedins_name (机构名), medfee_sumamt (金额), setl_id (结算号)
- 注意: 不需要先计算基线阈值，直接排序即可

### TASKS
1. 编写 ClickHouse SQL: SELECT psn_no, fixmedins_name, medfee_sumamt, setl_id FROM fqz_gz_jzsj_all_ql ORDER BY medfee_sumamt DESC LIMIT 100
2. 执行 SQL 获取结果集
3. 输出审计报告，列出金额最高的 100 条记录
```

**Gate 1 Validation:**
```json
{
  "passed": true,
  "checks": [
    {"rule": "RANKING_NO_GROUPBY", "passed": true, "msg": "方法论未提及 GROUP BY"},
    {"rule": "THRESHOLD_MATCH_BUSINESS", "passed": true, "msg": "排名类查询跳过阈值"}
  ]
}
```

**Step 4: Coder Agent (with Gate 2)**

生成的 SQL：
```sql
SELECT 
    psn_no,
    fixmedins_name,
    medfee_sumamt,
    setl_id
FROM fqz_gz_jzsj_all_ql
ORDER BY medfee_sumamt DESC
LIMIT 100
```

**Gate 2 SQL Semantics Check:**
```json
{
  "passed": true,
  "checks": [
    {"rule": "NO_GROUPBY_IN_RANKING", "passed": true},
    {"rule": "VALID_ORDER_BY", "passed": true},
    {"rule": "LIMIT_PRESENT", "passed": true}
  ]
}
```

**Step 5: SQL Execution**
```json
{
  "status": "SUCCESS",
  "row_count": 100,
  "sample_data": [
    {"psn_no": "P001", "fixmedins_name": "XX医院", "medfee_sumamt": 125000, "setl_id": "S001"},
    {"psn_no": "P002", "fixmedins_name": "YY医院", "medfee_sumamt": 98000, "setl_id": "S002"}
  ]
}
```

**Step 6: Gate 3 - Result Intent Matching**
```json
{
  "passed": true,
  "match_score": 0.95,
  "checks": [
    {"check": "RESULT_HAS_KEY_FIELDS", "passed": true, "fields": ["psn_no", "medfee_sumamt", "setl_id"]},
    {"check": "RESULT_SORTED_DESC", "passed": true, "first_row_amount": 125000, "last_row_amount": 8500},
    {"check": "RESULT_COUNT_MATCHES_EXPECTATION", "passed": true, "expected": 100, "actual": 100}
  ]
}
```

**Step 7: Reporter Output**

输出审计报告，正确列出金额最高的 100 条单次结算记录。

---

## 五、实施路线图

| 阶段 | 目标 | 工作量 | 风险 | 关键交付物 |
|------|------|--------|------|------------|
| **Phase 1** | Query Classifier + Intent Validator | 2 周 | 高 | - QueryClassifier 类<br>- IntentValidator 类<br>- 更新 threshold_matrix.yaml<br>- Gate 1 集成到 agent_graph.py |
| **Phase 2** | SQL Semantics Checker + Auto Fixer | 1.5 周 | 中 | - SQLSemanticsValidator 类<br>- SQLAutoFixer 类<br>- Gate 2 集成到 coder_agent.py |
| **Phase 3** | History Context Filter | 1 周 | 低 | - HistoryContextFilter 类<br>- 集成到 ContextBuilder<br>- 便签衰减配置 |
| **Phase 4** | Enhanced Critic + Orchestrator | 1.5 周 | 中 | - 增强 reflection_agent.py<br>- AuditOrchestrator 类<br>- Gate 3 集成<br>- 多轮修正流程配置 |
| **Phase 5** | Observability Layer | 1 周 | 低 | - DecisionLogger 类<br>- Audit Trail 数据模型<br>- 可视化 Dashboard |
| **Phase 6** | 全链路集成测试 | 1.5 周 | 中 | - QA-CUST-27 回归测试<br>- Benchmark 全量运行<br>- 性能压测<br>- 文档更新 |

**总计：8.5 周**

---

## 六、关键指标与验收标准

| 指标 | 当前值 | 目标值 | 验收方法 |
|------|--------|--------|----------|
| QA-CUST-27 Ground-Truth 通过率 | 0% | 100% | Benchmark 回归测试 |
| 意图理解准确率 | 85% | 95% | Query Classifier 准确率测试 |
| SQL 语义错误拦截率 | 60% | 90% | SQL Semantics Checker 单元测试 |
| 错误便签过滤率 | 0% | 80% | History Context Filter 集成测试 |
| 多轮修正成功率 | 40% | 85% | Critic Agent 回归测试 |
| 全链路延迟增加 | - | < 500ms | 性能压测 |

---

## 七、关键文件修改清单

| 文件路径 | 修改内容 | 优先级 |
|----------|----------|--------|
| `app/core/query_classifier.py` | 新增：QueryClassifier 类 | P0 |
| `app/core/intent_validator.py` | 新增：IntentValidator 类 | P0 |
| `app/core/sql_semantics.py` | 新增：SQLSemanticsValidator + SQLAutoFixer | P0 |
| `app/core/history_filter.py` | 新增：HistoryContextFilter 类 | P1 |
| `app/core/orchestrator.py` | 新增：AuditOrchestrator 类 | P1 |
| `app/agents/reflection_agent.py` | 增强：多维度诊断逻辑 | P1 |
| `app/core/agent_graph.py` | 修改：添加 Gate 1/2/3 节点 | P0 |
| `app/agents/coder_agent.py` | 修改：集成 SQL Semantics Check | P0 |
| `configs/threshold_matrix.yaml` | 修改：添加 query_type_routing | P0 |
| `prompts/planner.yaml` | 修改：增强阈值策略引用提示 | P1 |
| `app/core/context/funnel.py` | 修改：集成 QueryClassifier | P0 |
| `app/core/context/gates.py` | 修改：添加 Gate 1/2/3 路由逻辑 | P0 |
| `app/observability/decision_logger.py` | 新增：DecisionLogger 类 | P2 |

---

## 八、风险评估与缓解策略

| 风险项 | 概率 | 影响 | 缓解策略 |
|--------|------|------|----------|
| Query Classifier 误判 | 中 | 高 | 增加人工确认环节，对于低置信度分类触发 Human Gateway |
| SQL Auto Fixer 修复失败 | 低 | 中 | 修复失败后触发 Critic 诊断，而非直接执行 |
| Gate 校验增加延迟 | 高 | 中 | 异步校验，仅对高风险操作同步拦截 |
| 历史便签过滤过度 | 中 | 低 | 设置最小保留数量，避免完全清空上下文 |
| 多轮修正循环 | 低 | 高 | 设置最大重试次数（3次），触发 Escape Hatch |

---

## 九、后续行动建议

1. **Phase 1 启动前**：完成 Query Classifier 的训练数据标注（约 200 条审计问题样本）
2. **Phase 2 启动前**：梳理完整的 SQL 语义规则库（约 50 条规则）
3. **Phase 3 启动前**：设计便签有效性的评估指标（历史纠正次数统计）
4. **Phase 4 启动前**：定义 Critic Agent 的诊断维度优先级
5. **Phase 5 启动前**：确定 Decision Logger 的存储方案（SQLite vs PostgreSQL）

---

> **声明**：本方案为架构优化规划文档，尚未进入实施阶段。所有代码设计仅为概念示意，实际实现需根据项目约束调整。