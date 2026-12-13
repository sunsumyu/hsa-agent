# Argus-Agent 端到端数据流与全组件实战演练指南

> 本文档以真实数据库表 `fqz_fymx_test` 中的业务数据为例，完整追踪一次自然语言审计提问从进入状态机到输出最终报告的**每一步数据流转、状态变更与 100% 全组件源码深度解析**。
>
> 🔗 返回全域文档总索引：[docs/README.md](file:///f:/chain/argus-agent/docs/README.md)

---

## 目录

- [1. 全链路流转总览与全组件导航表](#1-全链路流转总览与全组件导航表)
- [2. 示例数据准备](#2-示例数据准备)
- [3. 逐帧数据流转拆解（主干视角）](#3-逐帧数据流转拆解主干视角)
  - [Step 0：入口装配 `AuditState`](#step-0入口装配-auditstate)
  - [Step 1：`ALIGNER`（前置语义对齐与状态清洗）](#step-1aligner前置语义对齐与状态清洗)
  - [Step 2：`PLANNER`（模型分流 + 逻辑拆解 + Gate 1）](#step-2planner模型分流--逻辑拆解--gate-1)
  - [Step 3：`SQLEXEC`（选表、写 SQL、门禁拦截、查 ClickHouse）](#step-3sqlexec选表写-sql门禁拦截查-clickhouse)
  - [Step 4：条件路由（`route_sqlexec_post`）](#step-4条件路由route_sqlexec_post)
  - [Step 5：`CONSOLIDATOR`（防投毒入库与经验固化）](#step-5consolidator防投毒入库与经验固化)
  - [Step 6：`REPORTER`（确定性对账与五章节渲染）](#step-6reporter确定性对账与五章节渲染)
- [4. 核心节点与全组件深度细节章节（Deep Dive）](#4-核心节点与全组件深度细节章节deep-dive)
  - [4.1 深度解析 Step 1：`ALIGNER`（指代消解 / 四层语义漏斗 / 状态清洗）](#41-深度解析-step-1aligner指代消解--四层语义漏斗--状态清洗)
  - [4.2 深度解析 Step 2：`PLANNER`（FastRouter 档位分流 + 拆解方法论 + Gate 1）](#42-深度解析-step-2plannerfastrouter-档位分流--拆解方法论--gate-1)
  - [4.3 深度解析 Step 3：`SQLEXEC`（选表 -> 写 SQL -> Gate 2 -> 查 ClickHouse）](#43-深度解析-step-3sqlexec选表---写-sql---gate-2---查-clickhouse)
  - [4.4 深度解析 `Memory` 记忆中枢（3 倍粗排 + 4 因子混合精排 + 防投毒入库）](#44-深度解析-memory-记忆中枢3-倍粗排--4-因子混合精排--防投毒入库)
  - [4.5 深度解析 `RAG` 政策检索链路（MQE/HyDE + BM25 + RRF + Rerank API 降级）](#45-深度解析-rag-政策检索链路mqehyde--bm25--rrf--rerank-api-降级)
  - [4.6 深度解析 `CRITIC` 自愈、`HUMAN_APPROVAL` 挂起与 `LLMProvider` 底座](#46-深度解析-critic-自愈human_approval-挂起与-llmprovider-底座)
  - [4.7 深度解析：消息清洗、上下文压缩与跨厂商协议归一化（含前后对比实例）](#47-深度解析消息清洗上下文压缩与跨厂商协议归一化含前后对比实例)
  - [4.8 深度解析：外围与横切组件（API/SSE 流式层、动态阈值、规则算子库、安全与可观测）](#48-深度解析外围与横切组件apisse-流式层动态阈值规则算子库安全与可观测)
- [5. 本地可观测实操命令](#5-本地可观测实操命令)

---

## 1. 全链路流转总览与全组件导航表

```mermaid
flowchart TD
    API["HTTP / SSE 接入层 (app/api)"] --> Q["输入: 查一下六盘水市男性患者开具益母草颗粒的违规明细，并汇总总金额"]
    Q --> S0["Step 0: 初始化 AuditState\n(state_governance + message_sanitizer)"]
    S0 --> S1["Step 1: ALIGNER\n指代消解 / 四层语义漏斗 / 状态清洗"]
    S1 --> S2["Step 2: PLANNER\nFastRouter 档位分流 + 拆解方法论 + Gate 1"]
    S2 -->|通过| S3["Step 3: SQLEXEC\n选表(fqz_fymx_test) -> 写SQL -> Gate 2(sqlglot) -> 查ClickHouse"]
    S2 -->|Gate 1 拦截| CR["CRITIC 反思诊断"]
    S3 -->|报错 / 异常 且 retry_count < 1| CR
    CR -->|方法论错| S2
    CR -->|SQL执行错| S3
    S3 -->|触发高风险门控| HA(["HUMAN_APPROVAL 人工挂起"])
    S3 -->|sql_validated=True & raw_data非空| S5["Step 5: CONSOLIDATOR\n防投毒校验 + 经验沉淀"]
    S5 --> S6["Step 6: REPORTER\nPython 确定性对账 + 五章节渲染"]
    S6 --> END(["END 结束 & SSE 推流完成"])
```

| 组件 / 节点 | 定位与触发时机 | 深度细节章节 | 核心源码入口 |
| :--- | :--- | :--- | :--- |
| **Step 1: `ALIGNER`** | [主干视角](#step-1aligner前置语义对齐与状态清洗) | [4.1 深度解析 `ALIGNER`](#41-深度解析-step-1aligner指代消解--四层语义漏斗--状态清洗) | [aligner_node_orchestrator.py](file:///f:/chain/argus-agent/domains/hsa/agents/aligner_node_orchestrator.py) |
| **Step 2: `PLANNER`** | [主干视角](#step-2planner模型分流--逻辑拆解--gate-1) | [4.2 深度解析 `PLANNER`](#42-深度解析-step-2plannerfastrouter-档位分流--拆解方法论--gate-1) | [agent_graph.py](file:///f:/chain/argus-agent/domains/hsa/orchestration/agent_graph.py#L69-L135) |
| **Step 3: `SQLEXEC`** | [主干视角](#step-3sqlexec选表写-sql门禁拦截查-clickhouse) | [4.3 深度解析 `SQLEXEC`](#43-深度解析-step-3sqlexec选表---写-sql---gate-2---查-clickhouse) | [coder_agent.py](file:///f:/chain/argus-agent/domains/hsa/agents/coder_agent.py) |
| **Memory 记忆中枢** | 贯穿 `LLMProvider` 与 `CONSOLIDATOR` | [4.4 深度解析 `Memory`](#44-深度解析-memory-记忆中枢3-倍粗排--4-因子混合精排--防投毒入库) | [manager.py](file:///f:/chain/argus-agent/app/core/memory/manager.py) |
| **RAG 混合检索** | `Planner` / `Coder` 按需调用 | [4.5 深度解析 `RAG`](#45-深度解析-rag-政策检索链路mqehyde--bm25--rrf--rerank-api-降级) | [tool.py](file:///f:/chain/argus-agent/app/core/rag/tool.py) |
| **Critic / 挂起 / 模型层** | 容错打回、人工复核与统一供模 | [4.6 深度解析容错与底座](#46-深度解析-critic-自愈human_approval-挂起与-llmprovider-底座) | [reflection_agent.py](file:///f:/chain/argus-agent/domains/hsa/agents/reflection_agent.py) |
| **消息清洗与上下文压缩** | 每次状态写入与调 LLM 前后 | [4.7 深度解析清洗与压缩](#47-深度解析消息清洗上下文压缩与跨厂商协议归一化含前后对比实例) | [message_sanitizer.py](file:///f:/chain/argus-agent/app/core/memory/message_sanitizer.py) |
| **API / 阈值 / 规则 / 可观测** | 接入推流、动态阈值、算子与横切安全 | [4.8 深度解析外围与横切组件](#48-深度解析外围与横切组件apisse-流式层动态阈值规则算子库安全与可观测) | [chat_stream_coordinator.py](file:///f:/chain/argus-agent/app/api/chat_stream_coordinator.py) |

---

## 2. 示例数据准备

以 `fqz_fymx_test`（门诊与费用明细表）中的真实样本为例：

| `city_name` | `psn_name` | `gend` | `fixmedins_name` | `hilist_name` | `cnt` | `det_item_fee_sumamt` |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| 六盘水市 | 晋加洋 | `1`（男） | 六盘水市水城县木果镇杨家寨村卫生室 | 益母草颗粒 | 1.0 | 14.0 |
| 六盘水市 | 杨利华 | `1`（男） | 六盘水市盘县石桥镇新街居委会卫生室 | 益母草颗粒 | 1.0 | 7.0 |
| 六盘水市 | 吴恩质 | `1`（男） | 六盘水安琪儿妇产医院 | 益母草颗粒 | 2.0 | 11.2 |

> **示例提问**：`查一下六盘水市男性患者开具益母草颗粒的违规明细，并汇总总金额`

[↑ 返回目录](#目录)

---

## 3. 逐帧数据流转拆解（主干视角）

### Step 0：入口装配 `AuditState`
- **代码位置**：[agent_graph.py](file:///f:/chain/argus-agent/domains/hsa/orchestration/agent_graph.py)、[state.py](file:///f:/chain/argus-agent/app/core/state.py)、[case_state.py](file:///f:/chain/argus-agent/domains/hsa/state/case_state.py)、[state_governance.py](file:///f:/chain/argus-agent/app/core/state_governance.py)
- **数据结构**：
```python
state = {
    "messages": [HumanMessage(content="查一下六盘水市男性患者开具益母草颗粒的违规明细，并汇总总金额")],
    "session_id": "sess_001",
    "retry_count": 0,
    "metadata": {"user_id": "default_admin"}
}
```
- **处理细节**：`messages` 写入时自动经过 `_default_message_reducer`（委托 `message_sanitizer.trim_and_sanitize`），控制上下文上限（保留头 5 条 + 尾 25 条，最多 40 条），防止多轮膨胀。

### Step 1：`ALIGNER`（前置语义对齐与状态清洗）
> 👉 [点击查看 4.1 深度细节解析（指代消解 / 四层语义漏斗 / 状态清洗）](#41-深度解析-step-1aligner指代消解--四层语义漏斗--状态清洗)
- **核心动作**：提取提问 $\to$ 指代消解与轮次意图分类（`QUERY`）$\to$ 四层语义漏斗对齐 $\to$ 重置 `raw_data` / `sql_query` / `error_log` 等单轮临时字段。

### Step 2：`PLANNER`（模型分流 + 逻辑拆解 + Gate 1）
> 👉 [点击查看 4.2 深度细节解析（FastRouter 档位分流 + 拆解方法论 + Gate 1）](#42-深度解析-step-2plannerfastrouter-档位分流--拆解方法论--gate-1)
- **核心动作**：`FastRouter` 判定 `HEAVY/LIGHT` 档位 $\to$ `PlannerAgent` 只拆解业务方法论与子任务（不写 SQL） $\to$ Gate 1 校验意图一致性。

### Step 3：`SQLEXEC`（选表、写 SQL、门禁拦截、查 ClickHouse）
> 👉 [点击查看 4.3 深度细节解析（选表 -> 写 SQL -> Gate 2 -> 查 ClickHouse）](#43-深度解析-step-3sqlexec选表---写-sql---gate-2---查-clickhouse)
- **核心动作**：检查 `FastRouter` 短路 $\to$ `SceneTableSelector` 锁定 `fqz_fymx_test` $\to$ 生成 SQL $\to$ Gate 2 (`sqlglot`) AST 审计 $\to$ ClickHouse 执行与结果脱敏截断。

### Step 4：条件路由（`route_sqlexec_post`）
- **代码位置**：[graph_route_coordinator.py](file:///f:/chain/argus-agent/domains/hsa/orchestration/graph_route_coordinator.py#L102-L151)
- **路由决策**：
  - 报错 / Gate 3 拦截且 `retry_count < MAX_RETRIES (1)` $\to$ 转入 `CRITIC`（[reflection_agent.py](file:///f:/chain/argus-agent/domains/hsa/agents/reflection_agent.py)）诊断后打回 `PLANNER` 或 `SQLEXEC`；
  - 触发高风险门控 $\to$ 转入 `HUMAN_APPROVAL` 提交至 `task_pool` 并挂起；
  - 本例 `sql_validated=True` 且 `raw_data` 有效 $\to$ 直接锁死路由至 **`CONSOLIDATOR`**（注：若 `ALIGNER` 阶段判定为 `execution_tier == "L2_MULTI_AGENT"`，则直接走 `MULTI_AGENT_HUB` 协同子代理集群后再汇入 `CONSOLIDATOR`）。

### Step 5：`CONSOLIDATOR`（防投毒入库与经验固化）
- **代码位置**：[consolidator_agent.py](file:///f:/chain/argus-agent/domains/hsa/agents/consolidator_agent.py)
- **内部处理**：检查 SQL 通过 AST 防投毒门禁后，将 `(问题 + 任务原型 + SQL)` 沉淀进语义经验库（FAISS / Qdrant），供后续相似问题复用。

### Step 6：`REPORTER`（确定性对账与五章节渲染）
- **代码位置**：[reporter_node_orchestrator.py](file:///f:/chain/argus-agent/domains/hsa/reporting/reporter_node_orchestrator.py)、[audit_metric_evaluator.py](file:///f:/chain/argus-agent/domains/hsa/reporting/audit_metric_evaluator.py)、[report_renderer.py](file:///f:/chain/argus-agent/domains/hsa/reporting/report_renderer.py)
- **内部处理**：
  1. **纯 Python 算账**：`AuditMetricEvaluator` 遍历 `state["raw_data"]`（自动通过 `row_totals_extractor` 剥离可能存在的 `UNION ALL` 汇总尾行，杜绝重复累加），精确计算出 `hard_count = 3` 笔、`hard_sum = 32.2` 元，彻底根除模型心算幻觉。
  2. **五章节确定性渲染与生命周期提交**：大模型仅负责根据真值归纳百字级核心核查结论；核查口径、脱敏明细表格、法规依据与风险等级全部由 `report_renderer` 用代码确定性拼装，并通过 `create_turn_commit_patch` 将本轮摘要写入记忆供多轮追问使用。

[↑ 返回目录](#目录)

---

## 4. 核心节点与全组件深度细节章节（Deep Dive）

### 4.1 深度解析 Step 1：`ALIGNER`（指代消解 / 四层语义漏斗 / 状态清洗）

- **总编排入口**：[aligner_node_orchestrator.py](file:///f:/chain/argus-agent/domains/hsa/agents/aligner_node_orchestrator.py)（`orchestrate_aligner_node`）

```mermaid
flowchart LR
    In[原始输入 raw_input] --> R["1. CoreferenceRewriter\n意图分流 + 指代展开"]
    R -->|CHITCHAT / RECALL / NOTE| DT["直接分流 direct_turn_handler\n不进 SQL 链路"]
    R -->|QUERY + 命中 fast_route_id| BP["旁路跳过语义漏斗"]
    R -->|QUERY 常规取证| F["2. SemanticFunnel 四层漏斗"]
    F --> C["3. 单轮状态清洗\n清空 raw_data / sql_query / retry_count"]
```

#### ① 指代消解与任务分流（`CoreferenceRewriter`）
- **源码**：[coreference_rewriter.py](file:///f:/chain/argus-agent/app/core/context/coreference_rewriter.py)（`resolve_coreference`）
- **干了什么**：
  1. **轮次意图分流**：把输入精准归类为 `QUERY`（数据取证）、`SYNTHESIS`（底稿汇编）、`RECALL`（工作记忆回溯）、`NOTE`（便签维护）或 `CHITCHAT`（闲聊）。非 `QUERY` 类型直接交由 [direct_turn_dispatcher.py](file:///f:/chain/argus-agent/app/core/context/direct_turn_dispatcher.py) 处理，省去后续全套 SQL 链路。
  2. **原子改写管道**：对多轮追问执行“触发 $\to$ 剥除 $\to$ 展开”。例如第 1 轮问过“*六盘水市男性患者开具益母草颗粒*”，第 2 轮只问“*其中安琪儿妇产医院的呢？*”，`CoreferenceRewriter` 会剥除句首“其中”，结合上下文还原为完整独立命题，并输出结构化 `TurnAnalysis(query, turn_type, entities, signals)`。

#### ② 四层语义白盒漏斗（`SemanticFunnel`）
- **源码**：[funnel.py](file:///f:/chain/argus-agent/domains/hsa/context/funnel.py)（`execute_alignment_flow`）
- **四层逐级穿透**：
  1. **L1 意图重写**（[funnel_intent_rewriter.py](file:///f:/chain/argus-agent/domains/hsa/context/funnel_intent_rewriter.py)）：调用轻量模型把口语提问拆解为结构化的 `rewritten_question`、`disease_keywords`（疾病词）、`hospital_levels`（机构等级词）。
  2. **L2 物理字典与 ICD-10 对齐**（[funnel_medical_aligner.py](file:///f:/chain/argus-agent/domains/hsa/context/funnel_medical_aligner.py)）：结合本地 [audit_knowledge_base.json](file:///f:/chain/argus-agent/domains/hsa/configs/audit_knowledge_base.json) 做子串 + 向量相似度匹配，把口语疾病词对齐到标准 ICD-10 编码范围（未命中时由 `get_icd10_by_llm()` 动态推理兜底）。
  3. **L3 图谱上下位推理与联邦侧载**（[funnel_hierarchy_sideload.py](file:///f:/chain/argus-agent/domains/hsa/context/funnel_hierarchy_sideload.py)）：若涉及“基层医疗机构/二级医院”等层级，通过 **Neo4j** 知识图谱多跳查出合规机构编码列表，直接侧载写入 ClickHouse 临时表 `temp_table`（Neo4j 不可用时自动降级模糊匹配）。
  4. **L4 统计基线参数封装**（`funnel_baseline_builder`）：构造双阶段探测基线策略 `baseline_meta`。

#### ③ 单轮临时状态清洗
- 在 `orchestrate_aligner_node` 返回字典时，显式覆盖上一轮残留：
  `raw_data=""`、`sql_query=""`、`sql_validated=False`、`error_log=None`、`retry_count=0`、`plan_retry_count=0`、`sql_retry_count=0`、`tool_step_count=0`。
  这是多轮连续提问时**防止上一轮 SQL 和数据串台到本轮报告**的关键防线。

[↑ 返回目录](#目录) | [↑ 回到流程图](#1-全链路流转总览与全组件导航表)

---

### 4.2 深度解析 Step 2：`PLANNER`（FastRouter 档位分流 + 拆解方法论 + Gate 1）

- **节点入口**：[agent_graph.py](file:///f:/chain/argus-agent/domains/hsa/orchestration/agent_graph.py#L69-L135)（`planner_node`）
- **规划主体**：[planner_agent.py](file:///f:/chain/argus-agent/domains/hsa/agents/planner_agent.py)

#### ① `FastRouter` 任务分流决策
- **源码**：[fast_router.py](file:///f:/chain/argus-agent/domains/hsa/skills/federated/fast_router.py)
- 若外部未手动指定 `model_id`，`planner_node` 会调用 `fast_router.classify(user_question)`：
  - 基于 `DEFAULT_RULE_CONFIG`（精确关键词 + 模糊关键词组合）判断请求属于 `KNOWN_RULE` / `KNOWN_ALGO` 还是 `UNKNOWN`；
  - 同时决定本次推理的算力档位 **`ModelTier.LIGHT`（低成本快速模型）或 `ModelTier.HEAVY`（旗舰强推理模型）**，持久化到 `state["metadata"]["model_id"]`，后续 `LLMProvider.chat()` 会自动按该档位选模。

#### ② 认知解耦：拆解方法论（Plan-and-Solve）
- **源码**：[planner_agent.py](file:///f:/chain/argus-agent/domains/hsa/agents/planner_agent.py)、[audit_intent_planner.py](file:///f:/chain/argus-agent/domains/hsa/planning/audit_intent_planner.py)
- **为什么不让 Planner 直接写 SQL？**
  - 按 [CONTEXT.md](file:///f:/chain/argus-agent/CONTEXT.md#L33-L36) 的**认知解耦原则**：人在同一口气里既想“业务规则”又想“ClickHouse 语法”极易注意力稀释，导致把“男性用妇科药”写成 `gend NOT LIKE '1%'`（主客体颠倒）。
  - 因此 `PlannerAgent` 只输出：**审计主体（`AuditSubject`）+ 违规特征（`ViolationFeature`）+ 任务原型（`AuditArchetype`）+ 拆解步骤（`tasks` / `methodology`）**，严禁在此阶段出现具体表名和 SQL 语法。

#### ③ Gate 1 意图一致性校验
- **源码**：[gates.py](file:///f:/chain/argus-agent/app/core/context/gates.py)（`QualityGate.validate_intent`、`intent_alignment_guard`）
- `planner_node` 执行完后立刻过 Gate 1：
  - 核查生成的 `methodology` 是否遗漏核心约束或出现逻辑自相矛盾；
  - **若未通过**：写入 `error_log` 并使 `retry_count + 1`，由 `route_planner_post`（[graph_route_coordinator.py](file:///f:/chain/argus-agent/domains/hsa/orchestration/graph_route_coordinator.py#L43-L62)）直接拦截送入 `CRITIC` 自愈，**绝不让错误的方法论流进 `SQLEXEC`**。

[↑ 返回目录](#目录) | [↑ 回到流程图](#1-全链路流转总览与全组件导航表)

---

### 4.3 深度解析 Step 3：`SQLEXEC`（选表 -> 写 SQL -> Gate 2 -> 查 ClickHouse）

- **总控入口**：[coder_agent.py](file:///f:/chain/argus-agent/domains/hsa/agents/coder_agent.py)（`AuditCoderAgent.execute`）

```mermaid
flowchart LR
    Start[进入 SQLEXEC] --> FR{命中 fast_route_id?}
    FR -->|是| Bypass["FastRouteExecutor\n跳过 LLM 直接调用算子"]
    Bypass -->|0行结果| Fallback["自动剔除标记\n降级回 LLM 路径"]
    FR -->|否| PA["1. CoderPromptAssembler\n选表 + 注入 Schema + 压缩历史"]
    Fallback --> PA
    PA --> LLM["2. LLM 生成 execute_audit_sql"]
    LLM --> G2["3. Gate 2 静态门禁\nsqlglot AST 恒假/只读校验"]
    G2 --> CH["4. ClickHouse 执行管道\n租户隔离 + 方言 Healer 自愈"]
    CH --> EX["5. 证据提取器\n脱敏 + 截断宏观保全"]
```

#### ① 已知规则物理短路（`FastRouteExecutor`）
- **源码**：[fast_route_executor.py](file:///f:/chain/argus-agent/domains/hsa/agents/fast_route_executor.py)
- 如果 `metadata["fast_route_id"]` 存在，直接跳过大模型生成，构造 `audit_medical_rule` 工具调用执行预验证 SQL 算子；
- **零行兜底（Fallback）**：如果静态算子查出 0 行（说明模板条件未命中当前数据），自动剔除 `fast_route_id` 并平滑退回下面的 LLM 动态推理。

#### ② 选表、Schema 注入与工具剪枝（`CoderPromptAssembler`）
- **源码**：[coder_prompt_assembler.py](file:///f:/chain/argus-agent/domains/hsa/agents/coder_prompt_assembler.py)、[scene_table_selector.py](file:///f:/chain/argus-agent/app/core/scene_table_selector.py)
- **三步防漂移组装**：
  1. **场景选表**：`SceneTableSelector` 读取 [domains/hsa/configs/schema_registry.yaml](file:///f:/chain/argus-agent/domains/hsa/configs/schema_registry.yaml) 的 `scene_table_mapping`，根据关键词锁定 1 张主表（如 `fqz_fymx_test`）+ 关联表，屏蔽其余几十张无关表。
  2. **注入中文语义与原型红线**：把字段的真实中文 `desc`、枚举规范（如 `gend LIKE '1%'`）以及 `ArchetypeRegistry` 结构不变式（如伴随缺失必须用 `NOT IN / LEFT JOIN`，禁止单行伪排除）注入 Prompt。
  3. **上下文压缩 & 工具剪枝**：`compact_coder_messages` 将超过 300 字符的旧 AI 公文压缩；`coder_agent.py` 只向模型暴露 6 个核心工具，杜绝工具选择幻觉。

#### ③ Gate 2 执行前神经符号门禁（`sqlglot` AST 审计）
- **源码**：[coder_quality_guard.py](file:///f:/chain/argus-agent/domains/hsa/agents/coder_quality_guard.py#L31-L56)、[sql_semantics.py](file:///f:/chain/argus-agent/app/core/sql_semantics.py)、[contradiction_detector.py](file:///f:/chain/argus-agent/app/core/guardrails/contradiction_detector.py)
- 大模型吐出 SQL 后、真正发往数据库前，先过两道静态检查：
  1. **只读安全审计（`SQLGuardian`）**：遍历 `sqlglot` 解析出的 AST 节点，严禁 `DROP / DELETE / UPDATE / INSERT` 及幻觉表名（如 `patient_info`）。
  2. **恒假矛盾与原型守卫（`ContradictionDetector`）**：拦截二元枚举全排除（`gend NOT LIKE '1%' AND gend NOT LIKE '2%'`）、区间倒置（`amt > 1000 AND amt < 100`）、全量分析非法 `LIMIT` 截断等反模式，**绝不让必空查询穿透到数据库**。

#### ④ ClickHouse 执行管道、方言自愈与证据保全
- **执行管道**：[sql_execution_pipeline.py](file:///f:/chain/argus-agent/domains/hsa/skills/sql/sql_execution_pipeline.py)
  - **元数据探针接管**：若模型发送 `DESCRIBE / SHOW COLUMNS`，直接拦截并从 `SchemaRegistry` 返回带中文注释的字段列表（不查物理库空注释）。
  - **租户隔离注入**：`inject_tenant_administrative_isolation` 自动追加多租户/行政区划隔离过滤。
  - **方言自愈（Healer）**：遇到 ClickHouse 方言或语法报错，由 [clickhouse_error_healer.py](file:///f:/chain/argus-agent/domains/hsa/protocol/clickhouse_error_healer.py) 自动修复并重试。
- **证据提取与脱敏**：[tool_evidence_extractor.py](file:///f:/chain/argus-agent/app/core/tool_engine/tool_evidence_extractor.py)、`evidence_truncation_policy`
  - 对敏感字段脱敏，并在超大结果集截断时于首行保全 `total_records` 与 `total_amount`；通过 `core_sql_resolver` 过滤探针 SQL，锁定主线业务 SQL。
  - 最后过 `run_quality_linter`（方言审查 + 数值异常检测）和 **Gate 3**（结果与意图对齐校验）。

[↑ 返回目录](#目录) | [↑ 回到流程图](#1-全链路流转总览与全组件导航表)

---

### 4.4 深度解析 `Memory` 记忆中枢（3 倍粗排 + 4 因子混合精排 + 防投毒入库）

- **核心源码**：[manager.py](file:///f:/chain/argus-agent/app/core/memory/manager.py)、[hybrid_reranker.py](file:///f:/chain/argus-agent/app/core/memory/hybrid_reranker.py)、[vector_adapter_factory.py](file:///f:/chain/argus-agent/app/core/memory/vector_adapter_factory.py)、[experience.py](file:///f:/chain/argus-agent/app/core/memory/experience.py)

1. **四层记忆体系**：
   - **L0 工作记忆**：当前会话的短期上下文与摘要；
   - **语义记忆（Semantic）**：存放在 FAISS / Qdrant 中的知识与规则向量；
   - **情景记忆（Episodic）**：`ExperienceManager` 沉淀的历史成功审计 SQL（Golden Examples）与诊断经验；
   - **感知记忆（Perceptual）**：多模态/结构化感知片段。
2. **向量库三后端与自动容灾**：
   - 通过 `VECTOR_STORE_BACKEND` 切换（默认本地进程内 `faiss`，可切 `qdrant` 或 `milvus`；企业模式 `MemoryHub` 由 `memory_mode` 控制切换）；
   - 当 `qdrant` / `milvus` 探测失败或不可达时，`get_vector_adapter()` 自动容灾降级回本地 `faiss_vector_adapter`。
3. **两阶段检索重排**：
   - **粗排（3 倍召回）**：`MemoryHub.recall()` 以 `top_k = limit * 3` 并发拉取语义、感知与情景三路候选集；
   - **精排（4 因子混合打分 + 哈希去重）**：`HybridReranker.rerank()` 在内存毫秒级计算综合分（零 GPU 成本且白盒可控）：
     $$\text{score} = \text{base\_score} \times 0.3 + \text{importance} \times 0.4 + \frac{1}{1 + 0.05 \times \Delta\text{days}} \times 0.1 + \min(\text{match\_count} \times 0.15,\ 0.3)$$
     兼顾向量语义、业务重要性、时间新鲜度（优先最新政策）与专有名词硬匹配（防止药品名张冠李戴）。
4. **防投毒门禁 & 动作缓存**：
   - `ExperienceManager` 在持久化经验 SQL 前必须过 AST 静态矛盾检测，拒绝脏 SQL 入库；
   - 高频提问可命中 `ActionCache`（[action_cache.py](file:///f:/chain/argus-agent/app/core/memory/action_cache.py)），直接复用已验证的结果。

[↑ 返回目录](#目录) | [↑ 回到流程图](#1-全链路流转总览与全组件导航表)

---

### 4.5 深度解析 `RAG` 政策检索链路（MQE/HyDE + BM25 + RRF + Rerank API 降级）

- **核心源码**：[tool.py](file:///f:/chain/argus-agent/app/core/rag/tool.py)、[rag_fusion_ranker.py](file:///f:/chain/argus-agent/app/core/rag/rag_fusion_ranker.py)、[law_rag_tools.py](file:///f:/chain/argus-agent/domains/hsa/skills/federated/law_rag_tools.py)

1. **何时触发**：当审计需要核对医保政策条文、适应症限制或开药天数规定时，由 `Planner` / `Coder` 调用 `query_law_database` 或 `RAGTool.search_knowledge_expanded()` 查出硬性政策阈值，再注入后续 SQL 过滤条件。
2. **多路扩展粗排**：
   - **MQE（多查询扩展）+ HyDE（假设性文档生成）** 扩写出多组查询；
   - 每组按 `limit * 3` 从语义向量库召回多路 Dense 列表，同时运行内置中英文分词的 **BM25 稀疏打分（`bm25_rank_hits`）**，确保医保编码（如 `YB0102001`）和专有名词不被漏掉。
3. **RRF 融合与 Rerank API 精排降级**：
   - 使用 **`rrf_fuse_ranked_lists(..., k=60)`** 融合 Dense 多路与 BM25 通道（$\sum \frac{1}{60 + \text{rank}_i(d)}$），消除余弦分与 BM25 分尺度差异，截取精排候选池（`max(limit * 2, 20)`）；
   - 调用 **`rerank_hits_with_api_or_fallback()`**：
     - 默认支持标准 `/v1/rerank` 协议与智源研究院开源模型 **`BAAI/bge-reranker-v2-m3`**（Apache 2.0 协议，支持 8K 长上下文，公有云可接 SiliconFlow / Jina，政务内网可无缝切换至 vLLM / Xinference 自建服务，零代码修改）；
     - 设 `0.5s` 硬超时熔断：一旦未配置 `RERANK_API_URL`、超时或限流，**自动平滑降级回 RRF 顺序**，最终渲染 Top-K 政策依据。

[↑ 返回目录](#目录) | [↑ 回到流程图](#1-全链路流转总览与全组件导航表)

---

### 4.6 深度解析 `CRITIC` 自愈、`HUMAN_APPROVAL` 挂起与 `LLMProvider` 底座

- **核心源码**：[reflection_agent.py](file:///f:/chain/argus-agent/domains/hsa/agents/reflection_agent.py)、[agent_graph.py](file:///f:/chain/argus-agent/domains/hsa/orchestration/agent_graph.py#L201-L213)（`critic_node`）/ [agent_graph.py](file:///f:/chain/argus-agent/domains/hsa/orchestration/agent_graph.py#L261-L288)（`human_approval_node`）、[checkpointer.py](file:///f:/chain/argus-agent/app/core/checkpointer.py)、[llm_provider.py](file:///f:/chain/argus-agent/app/core/llm_provider.py)

1. **`CRITIC` 反思闭环与防死循环熔断**：
   - 当 Gate 1/2/3 拦截、SQL 报错或查出可疑空集时进入 `CRITIC`；
   - `ReflectionAgent` 诊断错误归因后，由 `route_critic_post` 决定打回 `PLANNER`（方法论/意图错）还是 `SQLEXEC`（SQL 语法/字段错）；
   - 全局 `MAX_RETRIES` 锁死为 `min(settings.max_agent_retries, 1)`，绝不出现多轮乒乓死循环。
2. **`HUMAN_APPROVAL` 异步挂起与 `Checkpointer`**：
   - 触发高风险门控时进入 `human_approval_node`，将状态登记到 `task_pool.submit_task(thread_id, state, reason)` 并流转至 `END` 释放线程；
   - 配合 SQLite / PostgreSQL（`AsyncPostgresSaver`）Checkpointer 持久化状态快照，支持人工审批后或服务重启后按 `thread_id` 断点恢复。
3. **`LLMProvider` 统一模型供应层与基础设施池**：
   - 所有 Agent 的模型调用均收口至 `llm_provider.chat()`：自动读取 `FastRouter` 决定的 `HEAVY`/`LIGHT` 档位、自动执行 GSSC 上下文治理注入记忆经验、对接 [endpoint_pool_manager.py](file:///f:/chain/argus-agent/app/infra/endpoint_pool_manager.py) 与 [model_health_governor.py](file:///f:/chain/argus-agent/app/infra/model_health_governor.py) 做多端点故障转移，并统一接入 `UsageTracker` 计费与 `Langfuse` 可观测追踪。

[↑ 返回目录](#目录) | [↑ 回到流程图](#1-全链路流转总览与全组件导航表)

---

### 4.7 深度解析：消息清洗、上下文压缩与跨厂商协议归一化（含前后对比实例）

项目将“状态清洗、消息压缩、协议修复”按职责拆分为 **6 个正交深模块**，防止多轮对话串台、Token 撑爆及跨模型 400 报错：

#### ① `state_governance.py`（清洗“状态字典”与日志脱敏）
- **源码**：[state_governance.py](file:///f:/chain/argus-agent/app/core/state_governance.py)
- **解决痛点**：防止第 1 轮留下的 `raw_data` / `sql_query` 污染第 2 轮，并防止身份证/手机号明文打入日志。
- **实例对比**：
  - **清洗前**：`{"raw_data": "[{晋加洋, 14.0}]", "sql_query": "SELECT ...", "retry_count": 1, "certno": "52020319860802021X"}`
  - **清洗后**：轮首重置为 `{"raw_data": "", "sql_query": "", "retry_count": 0}`；日志快照自动脱敏为 `"520****021X"`。

#### ② `message_sanitizer.py`（修 Thinking 模型 400 报错 + 裁剪消息条数）
- **源码**：[message_sanitizer.py](file:///f:/chain/argus-agent/app/core/memory/message_sanitizer.py)
- **解决痛点**：LangChain 0.3 标准 `AIMessage` 序列化或多模型混跑时会丢失非标扩展字段 `reasoning_content`；而火山/豆包 Thinking 模式强制校验历史 `role="assistant"` 必须携带非空 `reasoning_content`，否则直接抛 `400 InvalidParameter`。
- **三大阵营推理协议差异对照**：

| 厂商 / 协议 | 推理内容存储方式 | 多轮回传要求 |
| :--- | :--- | :--- |
| **OpenAI (Chat)** | 不返回推理原文，仅在 `usage` 统计 `reasoning_tokens` | 无需回传，天然兼容标准协议 |
| **OpenAI (Responses)** | 拆分为独立 `type: "reasoning"`（摘要/加密块）与 `type: "message"` | 传 `previous_response_id` 或加密项 |
| **Anthropic (Claude)** | `content` 列表拆为 `type: "thinking"`（带 `signature`）和 `type: "text"` | 同轮工具调用原样带回；新轮次自动忽略 |
| **DeepSeek / 火山豆包** | 在 `message` 外挂同级非标字段 `reasoning_content` | DeepSeek 允许省略；**火山/豆包 Thinking 强制要求非空，否则报 400** |

- **实例对比**：
  - **清洗前**：`AIMessage(content="分析完毕，共3笔违规")` *(缺 `reasoning_content`，触发 400)*
  - **清洗后**：`sanitize_for_thinking_mode` 转写为 `HumanMessage(content="[Agent历史分析结果]\n分析完毕，共3笔违规")`（既绕过 400 校验，又省去回传几千字旧思考链的 Token）；同时 `trim_and_sanitize` 在消息超 40 条时保留**头 5 条 + 尾 25 条**。

#### ③ `tool_protocol_guard.py`（修复“孤儿工具消息” + 压缩旧工具长输出）
- **源码**：[tool_protocol_guard.py](file:///f:/chain/argus-agent/app/core/memory/tool_protocol_guard.py)
- **实例对比**：
  - **配对修复（`ensure_tool_pairing`）**：`[Human("查一下"), ToolMessage(id="call_1", content="...")]`（缺前置 `AIMessage.tool_calls` 会报 400）$\to$ 自动剔除孤儿消息变为 `[Human("查一下")]`。
  - **长输出脱水（`compress_tool_content`）**：旧轮次 `ToolMessage(content="[{...8000字明细...}]")` $\to$ 脱水压缩为简短摘要标记。

#### ④ `turn_history_compactor.py` & `context_budget_scheduler.py`（旧轮次脱水 + 预算调度）
- **源码**：[turn_history_compactor.py](file:///f:/chain/argus-agent/app/core/context/turn_history_compactor.py)、[context_budget_scheduler.py](file:///f:/chain/argus-agent/app/core/context/context_budget_scheduler.py)
- **实例对比**：
  - **压缩前**：`[第1轮问, 第1轮探针SQL, 第1轮3000字大报告, 第2轮问, 第2轮3000字大报告, 第3轮问, 第3轮当前工具链]`
  - **`compact_past_turns` 压缩后**：`[第1轮问, "已核查六盘水男性益母草违规3笔...", 第2轮问, "已核查安琪儿医院...", 第3轮问, 第3轮当前工具链(100%完整保留)]`（纯代码毫秒级脱水，不额外调 LLM）。

#### ⑤ `dialogue_sanitizer.py`（多厂商协议归一化：合并 System + 强制交替）
- **源码**：[dialogue_sanitizer.py](file:///f:/chain/argus-agent/app/core/protocol/dialogue_sanitizer.py)
- **实例对比**：
  - **清洗前**：`[System("你是审计专家"), Human("查A"), System("注意字段gend"), Human("查B")]`（中间夹杂 `System` 且连续两个 `Human`，会导致 Claude/部分开源模型拒答或空回复）
  - **清洗后**：`[System("你是审计专家\n注意字段gend"), Human("查A\n查B")]`（合并置顶唯一 `System`、自动注入 `ephemeral` 缓存控制、折叠连续同角色消息确保严格交替）。

#### ⑥ `compact_coder_messages` vs `evidence_truncation_policy`（专项截断）
- **Coder 专用**（[coder_prompt_assembler.py](file:///f:/chain/argus-agent/domains/hsa/agents/coder_prompt_assembler.py)）：将历史长度 `>300` 的排版公文截断为前 150 字 + `"... [前序审计结论已归档]"`，让 Coder 专注写 SQL。
- **结果集专用**（`evidence_truncation_policy`）：当 ClickHouse 返回 5000 行大结果集时，截断明细但在第 1 行强制注入 `{"total_records": 5000, "total_amount": 128500.50, "is_truncated": true}`，确保下游 `REPORTER` 对账分毫不差。

[↑ 返回目录](#目录) | [↑ 回到流程图](#1-全链路流转总览与全组件导航表)

---

### 4.8 深度解析：外围与横切组件（API/SSE 流式层、动态阈值、规则算子库、安全与可观测）

#### ① API 接入与 SSE 双轨流式推送层（`app/api/`）
- **核心源码**：[main.py](file:///f:/chain/argus-agent/app/api/main.py)、[chat_stream_coordinator.py](file:///f:/chain/argus-agent/app/api/chat_stream_coordinator.py)、[stream_circuit_breaker.py](file:///f:/chain/argus-agent/app/api/stream_circuit_breaker.py)、[stream_protocol_renderer.py](file:///f:/chain/argus-agent/app/api/stream_protocol_renderer.py)、[api/routes/](file:///f:/chain/argus-agent/app/api/routes)
- **职责**：统一封装 HTTP 路由（聊天、记忆宫殿、图状态查询、用量统计），通过 SSE 将状态机每个节点的进出进度、思考过程与最终报告实时推送给前端，并由 `stream_circuit_breaker` 提供流式超时与异常断路保护。

#### ② 动态阈值决策引擎（`app/core/threshold/`）
- **核心源码**：[threshold_intent_parser.py](file:///f:/chain/argus-agent/app/core/threshold/threshold_intent_parser.py)、[business_context_detector.py](file:///f:/chain/argus-agent/app/core/threshold/business_context_detector.py)、[threshold_decision_engine.py](file:///f:/chain/argus-agent/app/core/threshold/threshold_decision_engine.py)
- **职责**：针对“大额费用”“异常频次”等模糊表达，结合医院等级与科室场景（如三级医院住院 vs 村卫生室门诊、药店小额购药），动态选择分位数（P95/P99）或场景化基线阈值，杜绝硬编码“一刀切（如固定 5000 元）”导致的漏检与误报。

#### ③ 规则引擎与异常检测算法算子库（`domains/hsa/skills/rules/`）
- **核心源码**：[audit_rules.py](file:///f:/chain/argus-agent/domains/hsa/skills/rules/audit_rules.py)、[rule_execution.py](file:///f:/chain/argus-agent/domains/hsa/skills/rules/rule_execution.py)、[anomaly_algorithms.py](file:///f:/chain/argus-agent/domains/hsa/skills/rules/anomaly_algorithms.py)
- **职责**：存放经过业务验证的确定性 SQL 规则模板（如性别互斥、分解住院 `STRICT_STAY_SPLIT`）与统计离群检测算子（如 `DYNAMIC_VIX_SCAN`）。当 `FastRouter` 命中已知规则短路时，底层物理调用的就是这里的算子。

#### ④ 权限过滤、数据脱敏与全链路可观测
- **权限控制**：[permission_manager.py](file:///f:/chain/argus-agent/app/core/permission_manager.py) 按用户角色动态过滤可调用的 Skill 工具集。
- **数据脱敏**：[data_masker.py](file:///f:/chain/argus-agent/app/core/security/data_masker.py) 与 [raw_data_sanitizer.py](file:///f:/chain/argus-agent/app/data/raw_data_sanitizer.py)（含 `json_repair` 容错预清洗）确保姓名、身份证号、手机号在入模和渲染前合规脱敏。
- **全链路可观测**：[pipeline_tracker.py](file:///f:/chain/argus-agent/app/core/pipeline_tracker.py)、[structured_tracer.py](file:///f:/chain/argus-agent/app/core/structured_tracer.py) 与 [observability_service.py](file:///f:/chain/argus-agent/app/core/observability_service.py) 记录每个节点的输入输出、SQL 演进与耗时树，并上报至 Langfuse / Phoenix。
- **多领域扩展底座**：顶层通过 [cores/](file:///f:/chain/argus-agent/cores) 抽象通用门禁与状态基类，除医保审计门面 [domains/hsa/](file:///f:/chain/argus-agent/domains/hsa) 外，还并列支持法务合规智能体 [domains/legal/](file:///f:/chain/argus-agent/domains/legal)。

[↑ 返回目录](#目录) | [↑ 回到流程图](#1-全链路流转总览与全组件导航表)

---

## 5. 本地可观测实操命令

```powershell
# 1. 底座探活与数据采样（统一只读 CLI）
python tools/dev_toolkit.py db health
python tools/dev_toolkit.py db sample fqz_fymx_test
python tools/dev_toolkit.py db desc fqz_fymx_test
python tools/dev_toolkit.py graph health

# 2. 离线单模块放大镜观察（零外部依赖）
pytest tests/unit/core/test_coreference_rewriter_lockdown.py -v -s
pytest tests/unit/core/rag/test_rag_fusion_ranker_red.py -v -s
pytest tests/unit/test_contradiction_self_healing_simulation.py -v -s

# 3. 跑单条端到端问答并观察状态机日志
python tests/test_single_qa.py
python tools/dev_toolkit.py log recent

# 4. 启动 Web 服务并在浏览器 F12 -> Network -> EventStream 观察 SSE 实时推流
python -m app.main
```

[↑ 返回目录](#目录)
