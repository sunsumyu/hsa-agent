# HSA-Agent 技术设计文档 (Technical Design Document)

## 1. 项目背景与设计目标
HSA-Agent 是面向国家医保局 (HSA) 审计场景的高级智能体系统。其核心目标是在确保 **100% 物理安全性** 和 **数据隐私性** 的前提下，利用大语言模型 (LLM) 的逻辑推理能力，自动化处理复杂的医疗审计命题。

### 核心挑战
- **幻觉问题**：LLM 容易生成数据库中不存在的“幻觉”字段。
- **安全风险**：生成的 SQL 可能包含危险指令或导致生产库性能爆炸。
- **业务复杂性**：医疗审计涉及海量数据关联和复杂的政策合规判定。

---

## 2. 系统架构 (System Architecture)

### 2.1 整体流程
系统采用 **LangGraph** 构建的多智能体循环架构，实现了任务拆解、代码生成、物理校验、自愈修复的闭环。

```mermaid
graph TD
    A[用户审计命题] --> B{Smart Router}
    B -- 简单任务 --> C[Fast Track]
    B -- 复杂命题 --> D[Planner Agent]
    
    subgraph Reasoning Loop
        D --> E[Coder Agent]
        E --> F{SQLGuardian AST}
        F -- 拦截/修复 --> E
        F -- 通过 --> G[SQL Runner]
        G --> H[Result Evaluator]
        H -- 证据不足/报错 --> I[Reflection Agent]
        I --> E
    end
    
    H -- 达标 --> J[Report Renderer]
    J --> K[7-Dimension Audit Report]
```

### 2.2 核心节点说明
- **Planner Agent**: 负责将模糊的审计命题（如“检查分解住院”）拆解为具体的数据提取步骤。
- **Coder Agent**: 负责根据物理 Schema 生成 ClickHouse 方言的 SQL。
- **SQLGuardian**: 位于执行引擎前的“硬性拦截层”，基于 AST 语法树进行物理校验。
- **Report Renderer**: 执行最后的语义对齐验证，确保生成的结论完全忠实于 SQL 检索到的原始证据。

---

## 3. 关键技术细节

### 3.1 物理真实对齐 (Physical Truth Alignment)
为了解决 LLM 的幻觉问题，我们实现了 `SchemaManager`。
- **动态采样**：实时同步 ClickHouse 的物理元数据。
- **Schema 注入**：在 Coder Agent 的 Context 中注入当前表的真实字段列表及其业务含义。
- **字段纠错**：利用 Neo4j 构建的“医疗知识图谱”，将 LLM 生成的口语化字段（如 `fee_amt`）映射回物理字段（`medfee_sumamt`）。

### 3.2 SQLGuardian 安全哨兵
这是系统的核心安全防线，采用 `sqlglot` 进行 AST 级别的扫描：
1. **关键词黑名单**：严格拦截 `DROP`, `TRUNCATE`, `DELETE` 等 DDL/DML 操作。
2. **算力审计**：
    - 强制大表扫描必须带有 `setl_time` 或 `start_date` 分区键过滤。
    - 强制大表关联必须具备 `psn_no`（个人编号）索引。
    - 拦截无关联条件的笛卡尔积查询。
3. **行政隔离 (Administrative Isolation)**：根据租户 ID，在 AST 层强制注入 `aaa027 = 'xxxx'` 的 WHERE 条件。

### 3.3 认知记忆系统 (Cognitive Memory)
系统具备“越审越聪明”的能力：
- **经验固化**：在任务结束时，`Consolidator Agent` 会提取成功的 SQL 模板和典型的报错修复经验。
- **重要度加权**：基于 RAG 机制，在 Planner 规划阶段优先找回高价值的历史经验。

---

## 4. 评估体系 (HSA-Benchmark)
我们建立了一套 7 维度的工业级评估框架，用以衡量审计智能体的优劣：

| 维度 | 技术手段 | 目标 |
| :--- | :--- | :--- |
| **Faithfulness** | 证据锚点匹配 | 确保结论不脱离原始数据 |
| **Context Precision** | SQL 召回精度 | 减少无效数据的提取 |
| **SQL Correctness** | AST 语法校验 | 保证 SQL 100% 可执行 |
| **Evidence Strength** | 物理主键溯源 | 每条结论必须有 `setl_id` 支撑 |
| **Policy Compliance** | 规则库对撞 | 判定符合国家医保政策 |

---

## 5. 数据流与安全性 (Data & Security)
- **数据脱敏**：系统在传输层自动对姓名、身份证号等敏感信息进行掩码处理。
- **只读权限**：数据库连接强制使用 `readonly=1` 的 ClickHouse 账户。
- **审计日志**：每一条生成的 SQL、LLM 的思考过程以及安全拦截记录均被结构化持久化，支持全链路追溯。

---
*文档版本: V2.1*
*维护者: HSA-Agent 核心研发组*
