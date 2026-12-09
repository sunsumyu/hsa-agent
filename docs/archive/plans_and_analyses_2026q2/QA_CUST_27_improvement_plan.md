# QA-CUST-27 三维度低分根因分析与改进方案

> **文档版本**: v1.0  
> **创建日期**: 2026-06-23  
> **适用范围**: HSA 医保审计智能体 - Benchmark 优化  
> **相关案例**: QA-CUST-27 (High-Value / High-Frequency Anomaly Detection)

---

## 一、问题概述

### 1.1 Benchmark 评分结果

| 维度 | 得分 | 状态 |
|------|------|------|
| Success | 10/10 | ✅ 满分 |
| **Recall** | **7/10** | ⚠️ 需改进 |
| Precision | 10/10 | ✅ 满分 |
| Faithfulness | 10/10 | ✅ 满分 |
| Relevance | 10/10 | ✅ 满分 |
| **Professionalism** | **7/10** | ⚠️ 需改进 |
| **Interpretability** | **7/10** | ⚠️ 需改进 |
| **总分** | **61/70** | - |

### 1.2 Judge 反馈摘要

> "报告整体表现良好，成功完成任务，精准度、忠诚度和相关性都达到了较高水平。在召回方面，可补充 ICD-10 代码覆盖列表和 3 层敏感性分析，以更全面地证明扫描范围。在专业性上，虽然引用了政策依据，但可进一步补充具体的政策条文和条款编号，提升专业性。在可解释性上，若能根据任务情况添加相应的可视化辅助（如表格对比等），会让报告逻辑更加清晰易懂。"

---

## 二、维度一：Recall (7分) — 缺少扫描边界证明

### 2.1 失分根因

Judge 明确指出：报告没有展示"扫描了多少条记录、覆盖了多少时间范围、P95 阈值具体是多少、放宽到 P90 或 P99 会怎样"。

当前流程中，SQL 执行后直接返回 100 行明细给 Reporter，没有任何中间层去收集扫描边界元数据。Reporter 拿到的数据摘要只有"50 条，¥19,040.16"，完全不知道 P95 值是 379.42 还是其他值。

**痛点分析**：
- 在医保飞行检查或常规稽核中，"证明你做过完整扫描且无遗漏"与"抓出违规"同等重要
- 如果一份报告说"发现 50 条"，但没有全局基数（如：这 50 条是从 1 万条还是从 1 亿条记录里筛出来的），审计长根本无法对报告的健壮性进行背书

### 2.2 改进方案：扫描边界探针

在 SQLEXEC 节点中新增一个自动触发的"扫描边界探针"步骤。核心 SQL 执行完毕后，自动附带执行一条边界查询：

```sql
SELECT
  count(*) AS total_scanned,
  min(setl_time) AS min_time,
  max(setl_time) AS max_time,
  quantile(0.95)(medfee_sumamt) AS p95_val,
  quantile(0.90)(medfee_sumamt) AS p90_val,
  quantile(0.99)(medfee_sumamt) AS p99_val,
  countIf(medfee_sumamt > quantile(0.90)(medfee_sumamt)) AS p90_count,
  countIf(medfee_sumamt > quantile(0.99)(medfee_sumamt)) AS p99_count
FROM fqz_gz_jzsj_all_ql
WHERE setl_time >= subtractYears(today(), 5)
```

### 2.3 落地细节补充（防坑指南）

#### ⚠️ ClickHouse 语法微调

ClickHouse 中求分位数的标准语法是 `quantile(0.95)(medfee_sumamt)` 或 `quantileExact()` 等变体，不是标准 SQL 的 `PERCENTILE_CONT` 或 Oracle 的窗口函数语法。

**必须确保 Coder Agent 提示词中固化了 ClickHouse 的"方言（Dialect）"**，防止它写出 MySQL 或 Oracle 的传统窗口函数。

**示例对比**：
```sql
-- ❌ 错误（标准 SQL / Oracle 语法）
SELECT PERCENTILE_CONT(0.95) WITHIN GROUP (ORDER BY medfee_sumamt) FROM ...

-- ✅ 正确（ClickHouse 语法）
SELECT quantile(0.95)(medfee_sumamt) FROM ...
```

#### 性能优势

计算代价极低：
- ClickHouse 的 `quantile()` 和 `countIf()` 算法是基于内存高度优化的
- 由于边界探针与核心 SQL 共享相同的 `WHERE setl_time >= ...` 过滤条件，数据大概率已经被 ClickHouse 缓存（Page Cache）
- 追加这条查询的物理耗时通常在毫秒级，几乎不增加算力负担

### 2.4 Reporter 输出模板变更

在 GSSC 上下文构建器中新增 `<scan_boundary>` 标签，包含上述字段。Reporter 系统提示词增加强制要求：

```markdown
## 扫描边界证明（必填）

- 总扫描记录数: {total_scanned}
- 时间范围: {min_time} 至 {max_time}
- 阈值设定: P95 = ¥{p95_val}
- 敏感性分析:
  - P90 = ¥{p90_val} (会增加 {p90_count} 条记录)
  - P99 = ¥{p99_val} (会减少至 {p99_count} 条记录)
```

---

## 三、维度二：Professionalism (7分) — 政策引用过于笼统

### 3.1 失分根因

报告只引用了《医疗保障基金使用监督管理条例》（国务院令第 735 号）这一个笼统的文件名，没有指出具体条款编号和条文原文。

**痛点分析**：
- 大模型在引用法律法规时，极易产生"模糊占位符"（如：医保发〔2023〕X 号）或仅引用上位法（如《条例》本身），无法下沉到法条细则
- 在法律对抗中，这是不合格的证据链
- 对于"单次结算金额异常"这种审计场景，医保领域有对应的条款需要精确引用

### 3.2 改进方案：政策注册表

创建一个轻量级的政策注册表 `configs/policy_registry.yaml`，将审计任务模式映射到具体法规条款：

```yaml
# 大额结算异常检测
outlier_settlement:
  primary:
    law: "医疗保障基金使用监督管理条例"
    order: "国务院令第735号"
    effective_date: "2021-05-01"
    articles:
      - num: "第十五条"
        text: "定点医药机构不得通过虚构医药服务、分解住院、挂床住院等方式骗取医疗保障基金"
      - num: "第三十八条"
        text: "定点医药机构有分解住院、挂床住院、违反诊疗规范过度诊疗等情形之一的，由医疗保障行政部门责令改正"
  secondary:
    law: "医疗机构医疗保障定点管理暂行办法"
    order: "国家医保局令第2号"
    effective_date: "2021-01-01"
    articles:
      - num: "第四十三条"
        text: "定点医疗机构应严格执行医保支付政策和标准，不得将不属于医保基金支付范围的医疗费用纳入医保结算"
```

### 3.3 落地细节补充：动态版本防御

**问题**：医保政策（特别是各地方的慢病统筹封顶线、DRG 费率）具有强烈的时效性与地域性。

**解决方案**：在 YAML 中加入 `effective_date` 和可选的 `expiry_date` 字段。Planner 在注入政策时，应比对用例问题中的时域（如 2024 年），动态捞取当时有效的法条，防止"用 2026 年的新规去斩 2024 年的清朝官"。

**配置示例**：
```yaml
outlier_settlement:
  primary:
    law: "医疗保障基金使用监督管理条例"
    order: "国务院令第735号"
    effective_date: "2021-05-01"
    expiry_date: null  # null 表示至今有效
    articles:
      - num: "第十五条"
        text: "定点医药机构不得通过虚构医药服务..."
```

### 3.4 Planner 提示词变更

在 Planner 提示词中增加一个段落：当审计任务涉及大额/异常结算时，自动注入对应的政策条款。

**示例注入格式**：
```markdown
## 政策依据（自动注入）

根据《医疗保障基金使用监督管理条例》：
- 第十五条：定点医药机构不得通过虚构医药服务、分解住院、挂床住院等方式骗取医疗保障基金
- 第三十八条：定点医药机构有分解住院、挂床住院、违反诊疗规范过度诊疗等情形之一的，由医疗保障行政部门责令改正
```

---

## 四、维度三：Interpretability (7分) — 证据链展示方式弱

### 4.1 失分根因

这是三个低分维度中最值得关注的一个。问题不在于报告没有图（这是个简单排序任务，不需要 Mermaid），而在于数据展示方式让读者无法从证据链反推结论。

**关键问题**：SQL 使用了 `COUNT(*) OVER (PARTITION BY psn_no)` 窗口函数，在明细流没有去重（`setl_id` 级别）的情况下就强行进行了聚合，加上 `LIMIT 100` 后，导致前 100 行被同一个或少数几个大额患者的重复明细刷屏。

**实际数据**：
- 展示的 10 行中，只有 2 条是真正不同的记录
- psn_no `52000001000000003004833565` 出现了 2 次
- psn_no `52000001000000003004108338` 出现了 8 次（且 `patient_high_amount_count` = 4098）

**后果**：用户根本看不到"哪些医院和患者频繁出现大额结算"——这正是原始问题的核心诉求。

### 4.2 改进方案：两阶段视图拆分

用户的问题是"把大额的找出来（明细）" + "看看哪些频繁出现（统计）"。旧系统试图用一条 SQL 包揽两个截然不同的统计口径，方案将其拆分为：

**视图一：去重明细（按金额降序）**
```sql
SELECT DISTINCT ON (setl_id)
  psn_no, psn_name, fixmedins_code, fixmedins_name, 
  medfee_sumamt, setl_id, setl_time
FROM fqz_gz_jzsj_all_ql
WHERE medfee_sumamt > (SELECT * FROM p95)
  AND setl_time >= subtractYears(today(), 5)
ORDER BY medfee_sumamt DESC
LIMIT 100;
```

**视图二：聚合排序（按出现次数降序）**
```sql
SELECT 
  psn_no, 
  psn_name, 
  count(*) AS high_amount_count,
  sum(medfee_sumamt) AS total_amount
FROM fqz_gz_jzsj_all_ql
WHERE medfee_sumamt > (SELECT * FROM p95)
  AND setl_time >= subtractYears(today(), 5)
GROUP BY psn_no, psn_name
ORDER BY high_amount_count DESC
LIMIT 20;
```

### 4.3 落地细节补充：ClickHouse 专属去重语法

**关键问题**：ClickHouse 没有标准 SQL 里的 `DISTINCT ON` 语法。

**解决方案**：在明细中实现按 `setl_id` 唯一去重，Coder Agent 的 ClickHouse SQL 应该写为：

```sql
-- ✅ ClickHouse 专属去重语法
SELECT 
  psn_no, psn_name, fixmedins_code, fixmedins_name,
  medfee_sumamt, setl_id, setl_time
FROM fqz_gz_jzsj_all_ql
WHERE ...
ORDER BY medfee_sumamt DESC
LIMIT 100 BY setl_id  -- ClickHouse 专属：按 setl_id 去重

-- 或者使用聚合函数
SELECT 
  argMax(psn_no, medfee_sumamt) AS psn_no,
  argMax(psn_name, medfee_sumamt) AS psn_name,
  max(medfee_sumamt) AS medfee_sumamt,
  setl_id
FROM fqz_gz_jzsj_all_ql
WHERE ...
GROUP BY setl_id
ORDER BY medfee_sumamt DESC
LIMIT 100
```

**必须在 Coder 提示词中明确强调这一点**，否则大模型会生成报错的 SQL。

### 4.4 Reporter 输出模板变更

在 Reporter 提示词中增加"聚合优先展示"规则：

```markdown
## 数据发现展示规则

当发现结果中重复行超过 30% 时，要求 Reporter 自动生成两个视图：

### 视图一：按结算金额降序的唯一明细
（每个 setl_id 只出现一次）

| psn_no | psn_name | fixmedins_name | medfee_sumamt | setl_id | setl_time |
|--------|----------|----------------|---------------|---------|-----------|
| ...    | ...      | ...            | ...           | ...     | ...       |

### 视图二：按出现次数降序的患者/医院汇总
（展示频繁出现大额结算的主体）

| psn_no | psn_name | high_amount_count | total_amount |
|--------|----------|-------------------|--------------|
| ...    | ...      | ...               | ...          |
```

---

## 五、实施优先级与风险评估

### 5.1 优先级排序

| 改造项 | 影响维度 | 改动范围 | 风险 | 优先级 |
|--------|----------|----------|------|--------|
| 扫描边界探针 | Recall (+2~3) | `coder_agent.py` + Reporter prompt | 低 | **P0** |
| 数据去重聚合 | Interpretability (+2~3) | Coder prompt + Reporter prompt | 低 | **P0** |
| 政策注册表 | Professionalism (+2) | 新增 config 文件 + Planner/Reporter prompt | 极低 | P1 |

### 5.2 风险评估

**P0 改造（边界探针 + Coder 逻辑拆分）属于全局防御型改造**：
- 一旦上线，不仅能让 `QA-CUST-27` 满分
- 以后全量跑大额挂床、重复收费等其他所有基准用例时，Recall 和 Interpretability 都会产生泛化性的分数暴涨

**改动完全在提示词与外部配置层**：
- 核心应用引擎（Pipeline 调度、DI 容器、状态机）零改动
- 属于典型的"低风险、高召回"的企业级重构方案，非常值得立即执行

---

## 六、具体实施步骤

### 6.1 Phase 1: Recall 改进（P0）

**文件修改清单**：
1. `app/agents/coder_agent.py` - 新增边界探针自动执行逻辑
2. `app/core/context_builder.py` - 新增 `<scan_boundary>` 标签生成
3. `prompts/reporter.yaml` - 新增扫描边界证明段落模板
4. `prompts/coder.yaml` - 固化 ClickHouse `quantile()` 方言说明

**验收标准**：
- 执行任何含统计阈值的 SQL 后，自动附带执行边界探针
- Reporter 输出包含完整的扫描边界证明段落
- 三档敏感性分析（P90/P95/P99）数据完整呈现

### 6.2 Phase 2: Interpretability 改进（P0）

**文件修改清单**：
1. `prompts/coder.yaml` - 新增"两阶段视图拆分"规则 + ClickHouse `LIMIT 1 BY` 去重语法说明
2. `prompts/reporter.yaml` - 新增"聚合优先展示"规则

**验收标准**：
- 当任务要求"统计出现次数"时，自动生成两条 SQL（明细去重 + 聚合排序）
- 明细视图按 `setl_id` 完全去重
- 汇总视图按出现次数降序排列
- 报告展示两个独立表格

### 6.3 Phase 3: Professionalism 改进（P1）

**文件修改清单**：
1. 新建 `configs/policy_registry.yaml` - 政策条款注册表
2. `app/agents/planner_agent.py` - 新增政策注入逻辑
3. `prompts/planner.yaml` - 新增政策自动注入规则

**验收标准**：
- 政策注册表包含至少 10 个审计场景的政策映射
- 每个政策条款包含：law, order, effective_date, articles
- Planner 自动根据任务类型注入对应政策条款
- Reporter 输出包含精确的政策引用（条款号 + 原文）

---

## 七、预期效果

| 维度 | 当前得分 | 预期得分 | 提升幅度 |
|------|----------|----------|----------|
| Recall | 7 | 9~10 | +2~3 |
| Professionalism | 7 | 9 | +2 |
| Interpretability | 7 | 9~10 | +2~3 |
| **总分** | **61** | **67~69** | **+6~8** |

---

## 八、附录：关键代码示例

### 8.1 扫描边界探针实现（伪代码）

```python
# app/agents/coder_agent.py

async def _execute_core_sql(self, sql: str, ...):
    """执行核心 SQL 并自动附带扫描边界探针"""
    
    # 1. 执行核心 SQL
    result = await self._execute_sql(sql)
    
    # 2. 提取核心 SQL 的 WHERE 条件
    where_clause = self._extract_where_clause(sql)
    
    # 3. 生成并执行边界探针
    if self._should_run_boundary_probe(sql):
        boundary_sql = self._build_boundary_probe(where_clause)
        boundary_data = await self._execute_sql(boundary_sql)
        
        # 4. 注入到上下文
        self.state.scan_boundary = boundary_data
    
    return result

def _build_boundary_probe(self, where_clause: str) -> str:
    """构建扫描边界探针 SQL"""
    return f"""
    SELECT
      count(*) AS total_scanned,
      min(setl_time) AS min_time,
      max(setl_time) AS max_time,
      quantile(0.95)(medfee_sumamt) AS p95_val,
      quantile(0.90)(medfee_sumamt) AS p90_val,
      quantile(0.99)(medfee_sumamt) AS p99_val,
      countIf(medfee_sumamt > quantile(0.90)(medfee_sumamt)) AS p90_count,
      countIf(medfee_sumamt > quantile(0.99)(medfee_sumamt)) AS p99_count
    FROM fqz_gz_jzsj_all_ql
    WHERE {where_clause}
    """
```

### 8.2 ClickHouse 去重 SQL 模板（Coder Prompt 片段）

```markdown
## ClickHouse 专属语法说明

### 去重语法

ClickHouse **没有**标准 SQL 的 `DISTINCT ON` 语法。请使用以下方式：

**方式一：LIMIT BY（推荐）**
```sql
SELECT col1, col2, ...
FROM table
WHERE ...
ORDER BY sort_col DESC
LIMIT 100 BY unique_col  -- 按 unique_col 去重，最多返回 100 个不同的 unique_col
```

**方式二：argMax 聚合函数**
```sql
SELECT 
  argMax(col1, sort_col) AS col1,
  argMax(col2, sort_col) AS col2,
  unique_col
FROM table
WHERE ...
GROUP BY unique_col
ORDER BY ...
```

### 分位数语法

**ClickHouse 正确语法**：
```sql
SELECT quantile(0.95)(column_name) FROM table
```

**错误语法（不要使用）**：
```sql
-- ❌ 标准 SQL 语法（ClickHouse 不支持）
SELECT PERCENTILE_CONT(0.95) WITHIN GROUP (ORDER BY column_name) FROM table
```
```

---

## 九、参考资料

1. [ClickHouse 官方文档 - LIMIT BY 子句](https://clickhouse.com/docs/en/sql-reference/statements/select/limit-by)
2. [ClickHouse 官方文档 - 聚合函数 quantile](https://clickhouse.com/docs/en/sql-reference/aggregate-functions/reference/quantile)
3. 《医疗保障基金使用监督管理条例》（国务院令第735号）
4. HSA Agent 核心架构文档: `docs/HSA_Agent_Core_Architecture.md`

---

> **文档维护**: 本文档应随代码迭代同步更新。如实施过程中发现新的细节或问题，请及时补充到相应章节。
