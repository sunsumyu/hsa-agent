# HSA-Agent 核心架构与深度技术白皮书 (Deep Dive Technical Specification)

> **版本:** V3.0 (Enterprise Edition)
> **密级:** 内部核心开发参考
> **摘要:** 本文档详尽披露了 HSA-Agent 从用户输入到最终审计报告输出的全链路流转过程，涵盖底层数据访问机制、AST 安全防御、认知记忆网络以及联邦计算层。

---

## 目录 (Table of Contents)
1. [系统整体架构与状态机 (State Machine & Workflow)](#1-系统整体架构与状态机)
   - [1.1 核心状态流转 (AuditState)](#11-核心状态流转-auditstate)
   - [1.2 节点拓扑图 (Workflow Topology)](#12-节点拓扑图-workflow-topology)
   - [1.3 核心子智能体矩阵 (Core Sub-Agents Matrix)](#13-核心子智能体矩阵-core-sub-agents-matrix)
2. [第一阶段：输入解析与智能路由 (Input & Smart Routing)](#2-第一阶段输入解析与智能路由)
3. [第二阶段：规划与认知检索 (Planning & Cognitive Retrieval)](#3-第二阶段规划与认知检索)
4. [第三阶段：代码生成与工具调用 (Coder & Tool Invocation)](#4-第三阶段代码生成与工具调用)
5. [第四阶段：物理数据执行与安全防线 (Physical Execution & SQLGuardian)](#5-第四阶段物理数据执行与安全防线)
6. [第五阶段：质量门控与结果渲染 (Quality Gate & Rendering)](#6-第五阶段质量门控与结果渲染)
7. [第六阶段：记忆固化与自适应进化 (Consolidation & Evolution)](#7-第六阶段记忆固化与自适应进化)
8. [底层基础设施支持 (Infrastructure)](#8-底层基础设施支持)

---

## 1. 系统整体架构与状态机

HSA-Agent 的核心是基于 `LangGraph` 构建的多智能体状态机。整个业务流转依赖于高度结构化的 `AuditState` 上下文。

### 1.1 核心状态流转 (AuditState)
在整个执行周期内，状态机在各个 Node 之间传递 `AuditState` 对象：
```python
class AuditState(TypedDict):
    messages: Sequence[BaseMessage]        # 历史对话上下文 (带有自动裁剪防溢出)
    tasks: List[str]                       # 由 Planner 拆解的子任务列表
    sql_query: str                         # 当前执行的物理 SQL
    sql_history: List[str]                 # [V178.9] 完整的 SQL 演进证据链
    raw_data: str                          # 数据库返回的物理事实样本
    structured_report: AuditReport         # 最终的结构化渲染报告
    metadata: Dict[str, Any]               # 元数据 (包含租户ID、路由信息、耗时追踪)
    error_log: str                         # 异常追溯日志
    retry_count: int                       # 错误自愈的重试计数器 (默认上限3次)
    is_awaiting_human: bool                # 触发人机协作门控 (Human-in-the-loop)
    execution_trace: List[str]             # 结构化的执行轨迹链路 (StructuredTracer)
    temp_table: Optional[str]              # 联邦查询侧载产生的临时表指针
```

### 1.2 节点拓扑图 (Workflow Topology)
```text
[PLANNER] --> [SQLEXEC] (Coder) <----> [CRITIC] (Reflection/Self-Heal)
                  |
                  |-- (High Risk) --> [HUMAN_APPROVAL]
                  |
             (Success)
                  |
                  v
           [CONSOLIDATOR] --> [REPORTER] --> END
```

### 1.3 核心子智能体矩阵 (Core Sub-Agents Matrix)

在 HSA-Agent 多智能体 LangGraph 状态机中，各节点执行逻辑分别委托给高内聚的专业子智能体（Sub-Agents）：

1. **Planner Agent（规划智能体 - `PLANNER` 节点）**
   - **物理源码位置**：[`app/planner_agent.py`](file:///e:/chain/hsa-agent/app/planner_agent.py)
   - **核心职责**：意图强化与审计子任务拆解。调用 `neo4j_manager` 基于医学图谱拓宽模糊指令；侧载历史“避坑指南（Avoidance Guide）”与 Episodic 成功案例；调用 `fast_router` 进行智能分流与模型复杂度定级（Model Tiering）。
   
2. **Coder Agent（编码与执行智能体 - `SQLEXEC` 节点）**
   - **物理源码位置**：[`app/coder_agent.py`](file:///e:/chain/hsa-agent/app/coder_agent.py)
   - **核心职责**：数据库交火的最前线执行者。根据方法论生成 ClickHouse SQL 或 Neo4j Cypher ；结合 `schema_injector` 动态拉取物理表 DDL，并通过 AST（SQLGuardian）进行语句安全合法性保障，最终并行异步执行工具并提取 Trace。

3. **Reflection Agent（反射与自愈智能体 - `CRITIC` 节点）**
   - **物理源码位置**：[`app/reflection_agent.py`](file:///e:/chain/hsa-agent/app/reflection_agent.py)
   - **核心职责**：自愈诊断专家。当质量门控（Quality Gate）拦截到 SQL 执行报错、语义严重偏离、或者空数据返回时，Reflection Agent 强行接管流转，诊断 Error Log 并产生精准修复方案，反馈给 Coder Agent 触发自愈重试。

4. **Consolidator Agent（经验固化智能体 - `CONSOLIDATOR` 节点）**
   - **物理源码位置**：[`app/consolidator_agent.py`](file:///e:/chain/hsa-agent/app/consolidator_agent.py)
   - **核心职责**：经验结晶与进化引擎。在工作流成功执行后被触发，负责提取无错 SQL 范式写入 Episodic 记忆仓，并将调试阶段出现的报错抽象沉淀为 Avoidance 避坑指南，实现“越审越聪明”。

5. **Reporter Agent（报告渲染与对齐智能体 - `REPORTER` 节点）**
   - **物理源码位置**：[`app/report_renderer.py`](file:///e:/chain/hsa-agent/app/report_renderer.py) 与 [`app/rich_reporter.py`](file:///e:/chain/hsa-agent/app/rich_reporter.py)
   - **核心职责**：审计大底板渲染。调用 `llm_provider` 撰写符合国家医保审计规范的《核查结论》；通过 `booster` 语义事实对齐门校验，严防大模型发生跨层级语义偏离；最终输出包含 7 个评估维度的 Markdown 结构化报告。

6. **Human Approval Node（人机审批挂起节点 - `HUMAN_APPROVAL`）**
   - **物理源码位置**：挂接在 `app/agent_graph.py` 中的 `human_approval_node`
   - **核心职责**：人机协同隔离层（HITL）。在触发最高等级门控拦截、多轮自愈失败、或高危资金变动审计时强行挂起自动流转，向外部 `task_pool` 进行审计现场的持久化挂起，等待人类审计专家复核介入。

---

## 2. 第一阶段：输入解析与智能路由

当用户输入一个模糊的审计命题（如：“核查人民医院近期是否存在分解住院情况”）时，系统并不立即调用 LLM，而是通过 **Fast Route (快速路由层)** 进行拦截。

### 2.1 动作缓存拦截 (Action Compression)
`AuditPlannerAgent` 首先查询 `action_cache_manager`。如果当前用户的查询与历史高价值成功案例的语义相似度极高（>0.98），系统将直接返回缓存的执行计划和 SQL，实现 **毫秒级的路径压缩**，这在处理高频常规审计（如简单的违规词过滤）时可节省近 90% 的算力成本。

### 2.2 确定性规则路由 (FastRouter)
如果未命中缓存，输入进入 `app/fast_router.py` 进行分析：
- **精准匹配 (Exact Match)**：例如输入包含“性别冲突”或“男性妇科”，路由引擎立即置信度设为 1.0，直接路由到 `KNOWN_RULE` (目标 ID: `GENDER_CONFLICT`)。
- **模糊组合 (Fuzzy Group)**：如果同时出现“购药”和“频率”等词汇，路由引擎赋予 0.7~0.95 置信度，路由到 `HIGH_FREQ_DRUG_PURCHASE`。
- **算法路由 (Algo Route)**：如触发“变异指数”、“离群”，则路由到 `KNOWN_ALGO`。

**优势**：通过将已知的高频场景映射至确定性 Python 算子（`rule_engine` / `anomaly_detector`），彻底阻断了 LLM 产生“幻觉”的可能性，实现 **零延迟、零 Hallucination**。

### 2.3 复杂度定级 (Model Tiering)
对于未命中任何静态规则的输入（`UNKNOWN`），路由器执行复杂度预估：
- 包含“趋势、交叉、聚集”等词汇：分配给 `HEAVY` 级别模型（如 GPT-4 / Gemini-Pro）。
- 包含“定义、解释”等词汇：分配给 `LIGHT` 级别模型（如 7B/8B 轻量级模型）。

---

## 3. 第二阶段：规划与认知检索

对于需要 LLM 推理的复杂命题，进入 `AuditPlannerAgent` (规划者)。

### 3.1 意图强化 (Intent Enrichment)
调用 `neo4j_manager.expand_medical_intent(user_input)`。基于医学知识图谱，将模糊指令（如“骗保”）拓展为具体的审查方向（如“过度医疗、分解住院、串换药品”）。

### 3.2 混合上下文检索 (Hybrid Retrieval)
Planner 拥有三个维度的认知检索能力：
1. **Semantic (语义库)**：通过 `memory_hub.query` 提取相关的医学法律法规、政策说明（如《医疗保障基金使用监督管理条例》的具体条款）。
2. **Avoidance (避坑指南)**：提取 `avoidance_guides`，即过去系统在此类查询中经常犯的错误（如：“注意，提取金额必须使用 medfee_sumamt，不要使用 fee”）。
3. **Episodic (情景记忆)**：调用 `memory_hub.episodic.recall_experience`，提取过去解决类似问题的真实成功 SQL 案例。

### 3.3 任务拆解
结合 Prompt `PLANNER_PROMPT`，模型输出 `### METHODOLOGY`（审计方法论）和 `### TASKS`（执行步骤）。最多拆解为 3 个子步骤，压入 `AuditState` 传递给下一节点。

---

## 4. 第三阶段：代码生成与工具调用

进入 `AuditCoderAgent` (即 SQLEXEC 节点)，这是与底层数据交火的最前线。

### 4.1 动态上下文注入 (Schema Injector)
`schema_injector.py` 会扫描 Planner 下发的 Tasks，动态检索 ClickHouse 库的表结构，将 **最相关的物理表 DDL 与字段释义** 注入到 Coder 的上下文中。
同时，`permission_manager` 会验证当前租户/用户的权限，动态装配可用工具箱（Toolkits）。

### 4.2 核心工具集 (Core Tools)
Agent 根据任务自主选择工具（位于 `app/tools.py`）：
- `execute_audit_sql(sql)`：直接执行 SQL 进行事实提取。
- `lookup_medical_schema(keywords)`：用于反查表结构，避免字段幻觉。
- `query_fraud_ring(cypher)`：用于调用 Neo4j 图数据库，发现团伙欺诈。
- `federated_graph_sideloader(cypher)`：**联邦计算神器**，能在 Neo4j 中查找嫌疑人 ID 列表，并直接在 ClickHouse 内存中创建临时表 (`fqz_temp_sl_xxx`) 侧载数据，供后续 SQL 直接 `JOIN`。
- `manage_memory(action, content)`：允许 Agent 自主存储中间发现的线索。

### 4.3 异步并行执行 (Parallel Invocation)
CoderAgent 支持同时下发多个 ToolCall。系统使用 `asyncio.gather` 并行执行所有工具，大幅缩短 IO 等待时间，并记录 StructuredTracer 追踪日志。

---

## 5. 第四阶段：物理数据执行与安全防线

当 Agent 调用 `execute_audit_sql` 时，数据流并没有直接进入 ClickHouse，而是遇到了本项目最核心的安全拦截网：**SQLGuardian** (`app/security.py`)。

### 5.1 AST 级语法解剖 (sqlglot)
SQLGuardian 将纯文本 SQL 解析为抽象语法树 (AST)。
1. **基础防护**：遍历 AST 拦截 `DROP`, `TRUNCATE`, `DELETE`, `UPDATE` 节点，甚至拦截 MongoDB 风格的 `$gte` 等非 SQL 语法混入。
2. **防堆叠查询**：使用正则和 AST 分号检测，彻底掐断 SQL 注入堆叠执行。

### 5.2 真理对撞 (Truth Collision)
提取 AST 中的所有表名与列名：
- **表名验证**：必须在 `schema_registry` 白名单中，或者以合法前缀开头。自动修正大小写敏感问题（如自动修正为全大写的物理表名）。
- **字段验证**：将 AST 的 `exp.Column` 节点与 `SchemaManager` 动态缓存的物理字段精确对撞。发现幻觉字段（如 `fee_amt`）则直接抛出 `SecurityViolationError`，并借助 `FieldKG` 给出修正建议（提示改为 `medfee_sumamt`）。

### 5.3 算力审计 (Complexity Audit)
对于千万级乃至 18GB 结算大表查询，强校验 AST 的 `WHERE` 子句：
- 如果涉及大表关联，必须存在 `psn_no` 索引限制。
- 否则，必须存在 `setl_time` 或 `start_date` 时间分区限制。
- 如果没有，抛出异常，强制 LLM 重写。

### 5.4 行政区划隔离 (Administrative Isolation)
这是一种零信任的多租户设计。根据 `tenant_context`（如当前操作员属地代码 `3101`），SQLGuardian 会在底层强制篡改 AST，向查询中强行注入 `WHERE aaa027 = '3101'`，确保任何 Agent 都无法越权查询跨省市数据。

### 5.5 数据自愈与清理 (Healer & Sanitizer)
执行 ClickHouse 查询后，如果出现 `Code: 215` (GROUP BY 错误)，`_heal_group_by_215` 会基于 AST 进行一次底层自动补全并重试。
成功返回数据后，经过 Sanitizer 拦截：
- **物理熔断**：如果返回结果行数大于 `HARD_MELT_LIMIT` (200,000行)，直接崩溃阻断，防止内存 OOM。
- **动态脱敏**：对非 Benchmark 环境的数据强制执行 `[REDACTED/ENCRYPTED]` 掩码替换，保护患者隐私。

---

## 6. 第五阶段：质量门控与结果渲染

### 6.1 Linter 与数值对齐 (Quality Gate)
在返回结果前，`app/booster.py` 的质量门控介入：
- **数值矛盾校验**：扫描查回的数据集，如果发现“基金支付总额 (fund_pay_sumamt)”大于“医疗总费用 (medfee_sumamt)”这种违背物理常识的情况，直接阻拦，令 Agent `CRITIC` (Reflection 阶段) 重新修复。

### 6.2 报告渲染 (Report Renderer)
执行成功且门控通过后，进入 `REPORTER` 节点：
将大批量的 raw_data、SQL 证据链和初始 Methodology 混合。使用 `prepare_conclusion_prompt` 将原始数据转化为可读的自然语言审计结论。
最后执行 **语义对齐校验**：比对 LLM 生成的结论字符串是否过度引申了 SQL 的查询范围（Faithfulness 忠实度检测）。最终输出包含 7 个评估维度的 Markdown 结构化报告。

---

## 7. 第六阶段：记忆固化与自适应进化

### 7.1 Consolidator 固化器
这是系统“越审越聪明”的根本。在单次全链路成功后，`Consolidator Agent` 被触发：
1. **成功范式提取**：将本次成功的 User Input 和对应的物理无错 SQL 作为一组“<问题-答案>”对存入 Episodic Memory。
2. **陷阱反思**：提取本次 `error_log` 中的报错，总结为 `Avoidance Guide`（例如：“不能使用 AVG 计算金额，必须用 SUM”），压入 Semantic Memory 供后续查询避雷。

---

## 8. 底层基础设施支持

1. **分布式并发池 (Endpoint Pool Manager)**：应对 429 频控，底层 `llm_provider.py` 实现负载均衡和熔断轮询。
2. **结构化追溯 (StructuredTracer)**：生成的不仅是一份文本，而是带有 Hash Trace ID 的执行树，每一条工具调用都在审计链条上有证可查。
3. **联邦数据库融合**：打通了 `ClickHouse` (时序/OLAP结算明细) 与 `Neo4j` (知识图谱/团伙社交网络) 的次元壁，支持跨数据库联合执行。

> **结语:** HSA-Agent 不是一个简单的提示词工程包装，而是构建在物理 AST 拦截、内存跨库 Sideloading 与实时认知检索上的深层数据治理机器。其所有的设计基调均服务于 **数据安全、指令绝对忠实与生产级可用性**。
