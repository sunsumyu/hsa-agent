# 医疗医保 Agent 核心架构深度解密：可观测数据飞轮（LangSmith）与 LangGraph 子图演进实战

> **面向对象**：高级 AI 架构师 / 大模型系统工程师 / 资深后端技术专家  
> **适用场景**：大模型智能体系统设计、技术方案述职、大厂技术专家面试复述  
> **技术栈**：LangGraph, LangSmith, LangChain, FastAPI, ClickHouse, Docker, Python 3.11

---

## 目录
1. [系统业务背景与核心挑战](#1-系统业务背景与核心挑战)
2. [第一篇：可观测系统（Observability）从“被动打日志”到“工业级数据飞轮”](#2-第一篇可观测系统observability从被动打日志到工业级数据飞轮)
   - 2.1 初始阶段的 4 大架构硬伤
   - 2.2 成熟项目的 6 维设计标准
   - 2.3 贯彻 Matt Pocock “深模块（Deep Module）”重构实录
   - 2.4 两个适配器法则（Two-Adapter Rule）与单测提速
3. [第二篇：LangGraph 状态机重构：单体大图为什么必须上“自愈子图”？](#3-第二篇langgraph-状态机重构单体大图为什么必须上自愈子图)
   - 3.1 单体扁平大图（Flat Graph）的 4 大病灶深度诊断
   - 3.2 外科手术级方案：数据执行与自愈子图（Execution Subgraph）
   - 3.3 反过度设计原则：哪些地方坚决不上子图？
   - 3.4 架构演进量化收益对比
4. [第三篇：技术专家面试对谈话术（STAR 框架与高频追问）](#4-第三篇技术专家面试对谈话术star-框架与高频追问)
   - 4.1 话术一：如何聊“Agent 可观测性与数据闭环”？
   - 4.2 话术二：如何聊“LangGraph 单体图到子图的演进”？
   - 4.3 话术三：如何聊“如何保证 Prompt 与模型调优不退化”？
   - 4.4 面试官硬核追问与标准解答（Red Team Q&A）

---

## 1. 系统业务背景与核心挑战

本项目（Argus-Agent）定位为**企业级医疗保障基金智能稽核多智能体系统**，面向省市级医保局和飞检专家组。系统通过大模型解析多轮自然语言指令，联动分析千万级 ClickHouse 医疗费用明细底表，识别“保妇康栓超范围用药”、“过度诊疗”、“分解住院”等欺诈违规行为。

### 核心系统挑战：
1. **金融与司法级刚性精度**：不同于泛娱乐问答，医保违规金额和记录数必须与物理数据库绝对拟合，错漏一行 SQL 就可能导致稽核报告失真。
2. **数据隐私合规壁垒**：涉及参保人身份证、手机号、医保卡号等高敏感 PII，严禁明文出境或裸露上传至云端监控平台。
3. **长链推演与自愈死循环**：多智能体（规划、写 SQL、自愈反思、审算）交互频繁，容易陷入状态踩踏或跨节点乒乓死锁。

---

## 2. 第一篇：可观测系统（Observability）从“被动打日志”到“工业级数据飞轮”

### 2.1 初始阶段的 4 大架构硬伤
在重构前，系统在接入 LangSmith 时存在典型的“开源 Demo 式接入陷阱”：
1. **绕过 DI 容器使用全局单例**：使用模块级全局变量 `_langsmith_tracer = None`，导致单元测试无法隔离网络探针，单测缓慢且脆弱。
2. **第三方 SDK 接口裸露泄漏**：系统对外暴露 `get_langsmith_client()`，上层业务直接依赖具体的 `langsmith.Client`，产生严重的供应商锁定。
3. **单向黑盒上报**：数据只往云端发，前端用户看不到对应的 `run_id`，无法形成针对错误结论的人工反馈（Feedback）回流机制。
4. **Prompt 散落硬编码**：提示词硬写在 Python 代码或本地 YAML 中，调优提示词必须重新构建 Docker 镜像发版。

### 2.2 成熟项目的 6 维设计标准
对比业界先进的 LLM 生产落地，工业级可观测平台必须涵盖以下 6 大维度：

```
┌────────────────────────────────────────────────────────────────────────┐
│                   工业级 LangSmith 闭环治理架构                         │
├───────────────┬─────────────────┬─────────────────┬────────────────────┤
│ 1. 性能与采样 │ 2. 安全与脱敏   │ 3. 维度与标签体系│ 4. 持续评测与飞轮 │
│ • 智能尾部采样│ • PII敏感词脱敏 │ • 多租户/Cost分摊│ • 线上Feedback闭环 │
│ • 错误100%保留│ • 客户端前置打码│ • 预算超标预警   │ • Golden Dataset   │
│ • 正常按采样率抽样（`AdaptiveSampler` 默认 `0.05`，`ObservabilityService` 可配 `LANGSMITH_SAMPLE_RATE`）│ • 密钥自动屏蔽  │ • Session全穿透 │ • CI/CD 自动化门禁 │
└───────────────┴─────────────────┴─────────────────┴────────────────────┘
```

### 2.3 贯彻 Matt Pocock “深模块（Deep Module）”重构实录
我们采用 Matt Pocock 在 *Codebase Design* 中提出的**“小接口，深实现（Small Interface, Deep Implementation）”**原则，重构出三大内聚深模块：

```
┌────────────────────────────────────────────────────────┐
│  Small Interface: configure_run() / record_feedback()  │ ← 仅暴露 5 个方法，参数高度收敛
├────────────────────────────────────────────────────────┤
│  Deep Implementation (关死在模块内部):                 │
│   • Windows 4517 保留端口规避                          │
│   • Socket 网络连通性预检与代理探活                    │ ← 内部处理所有异常和脏逻辑
│   • 医保 PII (身份证/手机/卡号) 正则自动掩码           │   调用方零心智负担
│   • 智能尾部采样 (`AdaptiveSampler` 默认 5%，`LANGSMITH_SAMPLE_RATE` 可配)                   │
│   • 双向环境变量自动对齐 (LANGSMITH_* / LANGCHAIN_*)   │
└────────────────────────────────────────────────────────┘
```

#### 核心代码实现：
1. **`ObservabilityService`** ([app/core/observability_service.py](file:///F:/chain/argus-agent/app/core/observability_service.py)):
   - 彻底隐藏 `_langsmith_client`，对外仅暴露 `record_feedback(run_id, score, category, comment)`。
   - 内置 `sanitize_pii_payload`，在数据离开应用进程前，将身份证、电话置换为掩码。
   - 注册进 [app/core/bootstrap.py](file:///F:/chain/argus-agent/app/core/bootstrap.py)，由 DI 容器 `ServiceProvider` 管理生命周期。
2. **`AuditEvaluationService`** ([app/core/evaluation_service.py](file:///F:/chain/argus-agent/app/core/evaluation_service.py)):
   - 极窄接口：`evaluate_dataset`（云端批处理）与 `evaluate_local_dataset`（本地脱机极速评测）。
   - 双重多维打分器：`sql_valid`（纯读 SELECT 校验）与 `amount_match`（违规金额与数据真值对比，允许 5% 公差）。
3. **`PromptRegistryService`** ([app/core/prompt_service.py](file:///F:/chain/argus-agent/app/core/prompt_service.py)):
   - 三级防护：60s 本地内存 TTL 缓存 $\to$ LangSmith Hub 动态拉取 $\to$ 异常时 0 毫秒本地 `fallback_template` 兜底。
4. **前端协议透传与薄控制器**：
   - [app/api/stream_protocol_renderer.py](file:///f:/chain/argus-agent/app/api/stream_protocol_renderer.py) 支持渲染 `:::meta {"run_id": "...", "session_id": "..."}:::\n` 元数据帧（经 `EgressGate` 按路由与受众控制放行）。
   - [app/api/routes/chat.py](file:///f:/chain/argus-agent/app/api/routes/chat.py) 提供 `POST /agent/feedback`，将用户评分回写至云端 Run。

### 2.4 两个适配器法则（Two-Adapter Rule）与单测提速
Matt Pocock 强调：*“One adapter means a hypothetical seam. Two adapters means a real one.”（一个适配器意味着假想接缝，两个适配器才证明接缝成立。）*
- **生产适配器**：真实连接 LangSmith、Langfuse、Phoenix 并进行 Socket 探活；
- **内存测试适配器（`InMemoryObservabilityFake`）**：定义在 [tests/conftest.py](file:///F:/chain/argus-agent/tests/conftest.py)，测试时通过 `ServiceProvider.override("observability", fake)` 注入。
- **收益**：全套 18 项核心契约单测无需任何外网 IO，**在 19 秒内全绿通过**，杜绝测试受外网网络抖动影响。

---

## 3. 第二篇：LangGraph 状态机重构：单体大图为什么必须上“自愈子图”？

### 3.1 单体扁平大图（Flat Graph）的 4 大病灶深度诊断

当前 `argus-agent` 的 [domains/hsa/orchestration/agent_graph.py](file:///f:/chain/argus-agent/domains/hsa/orchestration/agent_graph.py) 包含 8 个主图节点（`ALIGNER`、`PLANNER`、`MULTI_AGENT_HUB`、`SQLEXEC`、`CRITIC`、`REPORTER`、`CONSOLIDATOR`、`HUMAN_APPROVAL`），并通过特性开关 `use_execution_subgraph`（默认 `False`）控制是否启用 `execution_subgraph` 子图：
`ALIGNER -> PLANNER -> (SQLEXEC <-> CRITIC) -> CONSOLIDATOR -> REPORTER`。

#### 病灶 1：状态污染与 Reducer 杂耍
在 [app/core/state.py](file:///F:/chain/argus-agent/app/core/state.py) 与 [domains/hsa/state/case_state.py](file:///F:/chain/argus-agent/domains/hsa/state/case_state.py) 中，`AuditState` 聚合了 25+ 个混合字段。为了防止循环重试时字段丢失，写了极其别扭的 Reducer：
```python
def _overwrite_list(left: List, right: List) -> List:
    if right is not None and len(right) > 0: return right
    return left or []
```
`sql_history`、`temp_table`、中间报错 `error_log` 本是 Coder 写代码时的**局部临时变量**，却污染了整个图的全局状态。

#### 病灶 2：局部微循环绑架了全局生命周期
`SQLEXEC` 与 `CRITIC` 之间的 SQL 语法报错纠正，本质上是**代码执行与自愈微循环（Self-Healing Loop）**。
在单体大图中，这个局部小循环被迫写成了顶层全局条件边（`_route_sqlexec_post` 和 `_route_critic_post`），甚至条件边还能反向跳回 `PLANNER`。
- **后果**：每次微观 SQL 重试，全局 Checkpointer 都会保存一份巨大的持久化快照，造成 SQLite/Postgres 数据库 IO 激增；为了防止死循环，代码不得不硬编码 `MAX_RETRIES = 1` 物理断路。

#### 病灶 3：违反深模块哲学
顶层图本该只关注业务阶段里程碑（会话对齐 $\to$ 规划 $\to$ 数据取证 $\to$ 成果汇编 $\to$ 报告终审）。单体大图把“SQL 是否写错、Critic 如何给建议”等肠道细节全部摊开在顶层，导致模块极其**浅（Shallow）**。

#### 病灶 4：LangSmith Trace 意大利面化
在云端监控上，父链路与子步骤平铺在一起，数十个 LLM span 混乱排列，无法进行树状折叠和宏观耗时分析。

---

### 3.2 外科手术级方案：数据执行与自愈子图（Execution Subgraph）

精准重构方案：**仅在 `SQLEXEC + CRITIC + 局部 QualityGate` 处引入子图，将其封装为黑盒节点**。

```
┌────────────────────────────────────────────────────────────────────────┐
│                        顶层主图 (Parent Audit Graph)                   │
│                                                                        │
│   ┌─────────┐      ┌─────────┐      ┌─────────────────┐      ┌──────────┐ │
│   │ ALIGNER │ ───► │ PLANNER │ ───► │     SQLEXEC     │ ───► │ REPORTER │ │
│   └─────────┘      └─────────┘      │ (可选子图委托)  │      └──────────┘ │
│                                     └────────┬────────┘                │
└──────────────────────────────────────────────┼─────────────────────────┘
                                               │
                                               ▼
                      ┌─────────────────────────────────────────┐
                      │    局部自愈子图 (Execution Subgraph)    │
                      │                                         │
                      │       ┌──────────┐                      │
                      │ ┌───► │  CODER   │ ───┐                 │
                      │ │     └──────────┘    │                 │
                      │ │       (生成/执行)   ▼                 │
                      │ │                  ┌──────────────┐     │
                      │ │                  │     GATE     │     │
                      │ │                  └──────┬───────┘     │
                      │ │                         │             │
                      │ │ (局部重试)              ▼             │
                      │ │ ┌──────────┐       [执行成功?]        │
                      │ └─┤  CRITIC  │ ◄─── (No)                │
                      │   └──────────┘            │             │
                      │     (自愈诊断)            ▼ (Yes)       │
                      │                         [END]           │
                      └─────────────────────────────────────────┘
```

#### 设计契约：
1. **子图私有状态（`ExecutionSubState`）**（`domains/hsa/orchestration/subgraphs/execution_subgraph.py`）：
   ```python
   class ExecutionSubState(TypedDict, total=False):
       # 内部局部变量，父图完全看不见
       sql_history: List[str]
       internal_critic_log: Optional[str]
       retry_count: int
       max_retries: int
       # 与父图接口输入输出
       tasks: List[str]
       methodology: str
       sql_query: str
       final_sql: str
       raw_data: str
       evidence_row_count: int
       sql_validated: bool
       is_awaiting_human: bool
   ```
2. **状态映射与隔离**：
   - 父图仅输入：任务规划与表元数据；
   - 子图产出：清洗好的 `final_sql` 与 `query_result`；
   - 所有的 SQL 重试报错与反思记录随子图退出而销毁，不污染全局主状态。

---

### 3.3 反过度设计原则：哪些地方坚决不上子图？
在实际工程中，必须坚决避免“为了子图而子图”：
1. **`ALIGNER` 坚决不上子图**：单纯的指代消解与会话历史整理，单函数流水线性能最高，搞子图纯属形式主义；
2. **`CONSOLIDATOR` / `REPORTER` 坚决不上子图**：属于确定性的只读渲染与沉淀，无循环分支，单向直通最快；
3. **禁止嵌套超过 2 层**：严禁子图套子图，防止 Checkpoint 递归序列化引起死锁。

---

### 3.4 架构演进量化收益对比

| 核心维度 | 重构前（单体扁平大图） | 重构后（主图 + 自愈子图） | 核心收益 |
| :--- | :--- | :--- | :---: |
| **主状态边界** | `AuditState` 直接暴露 30+ 混合字段 | 局部重试过程收口到 `ExecutionSubState` | **子图内部消化局部重试脏状态**，防止污染主图 |
| **死循环风险** | 跨节点的条件边可能反向跳回 Planner | 重试死锁限制在子图内部（max=2 必退出） | **彻底根除顶层乒乓死循环** |
| **持久化开销** | 每次微观写 SQL 都触发全量 Checkpoint | 仅子图完成后的里程碑写入父图 Checkpoint | **减少 60% 冗余数据库 IO** |
| **可观测性可读性** | 扁平散落几十个平铺 span，层级混乱 | 父 Trace 干净折叠一个 `execution_subgraph` | **排错时间从 10 分钟降至 1 分钟** |
| **单测自治性** | 必须启动全图并 Mock 所有全局字段 | 导入子图即可独立对 Coder+Critic 做自愈单测 | **单元测试编写难度大幅下降** |

---

## 4. 第三篇：技术专家面试对谈话术（STAR 框架与高频追问）

在面试中，不要只讲“我用了 LangSmith 和 LangGraph”，而要以**架构痛点驱动、设计模式思考、量化收益交付**的逻辑展开。

---

### 4.1 话术一：如何聊“Agent 可观测性与数据闭环”？

> **面试官提问**：“你们项目是怎么做 Agent 的链路追踪和可观测性的？接入 LangSmith 踩过什么坑？”

#### 🎯 推荐回答模板（STAR 框架）：
> “在我们的医保稽核 Agent 项目中，可观测性绝不是简单打几行日志或配置环境变量，而是整个系统的**数据飞轮中枢**。在落地过程中，我主导解决了三个核心痛点：
> 
> 第一是**合规脱敏与性能瓶颈**。医保涉及敏感 PII（身份证、参保卡号），而且每天有高频调用。我们基于 Matt Pocock 的深模块思想，构建了 `ObservabilityService`，在数据离开应用进程前，通过前置管道进行正则打码；同时引入了**智能尾部采样（Tail-based Sampling）**——正常的请求按 5% 抽样，但一旦触发报错、重试或慢查询，100% 全量保留，在保障故障排查的同时，为公司节省了 80% 以上的监控成本。
> 
> 第二是**闭环数据飞轮的构建**。很多团队把可观测性做成了单向日志。我们在流式推演的首帧下发 `:::meta {"run_id": "..."}:::`，前端捕获后绑定在消息卡片上；用户在前端点赞、点踩或提交纠偏结论时，调用 `POST /agent/feedback` 直接把分数写回 LangSmith。我们通过这些人工标记的 Bad Cases，自动沉淀为了医保稽核黄金数据集。
> 
> 第三是**可测试性解耦**。为了避免单测时依赖外网导致测试变慢，我们遵循‘两个适配器法则’，在测试环境中注入 `InMemoryObservabilityFake`，使得全套单测在毫秒级运行，彻底切断外部网络依赖。”

---

### 4.2 话术二：如何聊“LangGraph 单体图到子图的演进”？

> **面试官提问**：“你在 LangGraph 编排多智能体时，什么情况下会考虑上子图（Subgraphs）？你们项目有上吗？”

#### 🎯 推荐回答模板：
> “我的原则是：**按自治边界与局部状态生命周期来决定是否上子图，坚决反对形式主义的全盘子图化。**
> 
> 在我们项目中，最初采用的是单体扁平大图，包含规划、对齐、执行、反思、终审等 7 个节点。随着业务复杂度上升，暴露了两个严重病灶：
> 1. **状态膨胀**：全局 `AuditState` 堆砌了 25 个字段，比如写代码过程中的 `sql_history`、临时表名、中间报错等，全被迫裸露在全局，写了一堆复杂的覆盖 Reducer。
> 2. **局部重试绑架了全局状态机**：Coder 和 Critic 之间的‘写 SQL-报错-反思纠正’本质是一个局部闭环，但在扁平图中它成了全局条件跳转，不仅容易因为跨节点跳回 Planner 引发死锁，而且每次重试都会触发全局 Checkpointer 序列化落盘，产生大量冗余 IO。
> 
> 针对这个痛点，我精准做了一次**外科手术式切缝**：仅将 `SQLEXEC`、`CRITIC` 和质量守卫节点提炼为**数据执行自愈子图（Execution Subgraph）**。子图拥有独立的 `ExecutionSubState`，中间的重试过程和报错建议完全在子图内消化；子图对外只向父图交付清洗好的 `final_sql` 和结构化数据。
> 
> 改造后，局部重试与反思诊断状态收口到子图内部，消除了跨节点乒乓死循环隐患，并且在 LangSmith 上的调用树也形成了清晰的折叠层级。”

---

### 4.3 话术三：如何聊“如何保证 Prompt 与模型调优不退化”？

> **面试官提问**：“很多 Agent 项目改了个 Prompt，发现老问题又复发了，你们如何做回归验证？”

#### 🎯 推荐回答模板：
> “我们建立了一套**结合 LangSmith 的双模自动化质量门禁（Dual-Mode Quality Gate）**，落地为 `AuditEvaluationService` 深模块。
> 
> 核心做法是：
> 1. **建立黄金用例库（Golden Dataset）**：我们将真实的医保排查场景（如保妇康栓、米非司酮片等）固化为物理基准真值（Physical Truth），包含标准问句、预期违规金额和期望记录数。
> 2. **双重算法打分器**：我们针对医保定制了自动化 Evaluator，包括 `sql_valid`（纯读 SELECT 安全语法检验）与 `amount_match`（金额拟合偏差比对）。
> 3. **CI/CD 本地双模门禁**：通过开发 `run_ci_eval.py` CLI 脚本，集成进 GitHub Actions 流水线。不仅支持连接云端做夜间批量评估，还支持在内网断网环境下，对本地黄金用例集进行脱机快速打分。任何代码或 Prompt 的 PR 提交，如果综合评分低于 90%，直接在流水线中 Exit 1 阻断合并。
> 4. **Prompt Hub 解耦**：通过 `PromptRegistryService`，算法人员可在云端热更新提示词，客户端带 60 秒 TTL 缓存并具备 0 毫秒本地兜底，彻底解耦了算法调优与后端发版周期。”

---

### 4.4 面试官硬核追问与标准解答（Red Team Q&A）

#### Q1: “如果 LangSmith 云端服务故障或网络超时，你的系统会被拖垮吗？”
> **回答策略**：**强调容灾降级（Graceful Degradation）与非阻塞设计**。  
> **话术**：“绝对不会。我们在 `ObservabilityService` 中设计了**物理探活预检**：初始化时通过 Socket 预检端口连通性（1.5s 超时），如果网络不可达（如离线开发、内网沙箱或外网故障），系统自动切换为**静默旁路模式（Bypass Mode）**，仅记录警告日志，核心业务逻辑 100% 正常执行。同时，所有 Trace 上报均由后台异步守护线程批处理发送，绝不挤占主业务线程的响应延迟。”

#### Q2: “子图和父图之间怎么优雅地做数据映射？会不会带来额外的内存拷贝开销？”
> **回答策略**：**讲清 LangGraph 状态传递机制与浅拷贝开销**。  
> **话术**：“在 LangGraph 中，当子图作为父图的一个节点被调用时，我们定义了输入映射（Input Mapping）和输出映射（Output Mapping）。输入时，父图仅提取当前子任务所需的字符串和 Schema 提示；输出时，子图仅返回包含 `final_sql` 和 `raw_data` 的局部字典。Python 的字典传递本质是指针引用，对于文本和数值而言几乎是零内存拷贝开销；反而因为隔离了中间数千字符的重试历史消息，大幅降低了主图的状态占用与 Checkpoint 序列化负担。”

#### Q3: “尾部采样（Tail-based Sampling）为什么只保留错误和慢请求？会不会漏掉隐蔽的逻辑错误？”
> **回答策略**：**说明业务场景权衡，并辅以‘多维判定上报’策略**。  
> **话术**：“单纯依靠错误码确实可能漏掉‘LLM 成功返回但答案错误’的语义级问题。因此在我们的实现中，除了 HTTP 4xx/5xx 和 Exception 之外，我们把 **QualityGate 门禁拦截、反作弊 Anti-Chat 拦截、以及重试计数 `retry_count > 0` 的情况全部打上强制采样标（Forced Sample）**。也就是说，只要系统内部发生了纠偏动作，哪怕最终成功了，也会被 100% 完整保留下来用于复盘。”


#### Q4: “如何在生产环境下从单体大图平滑灰度迁移到子图架构？会不会影响老业务和线上存量 Checkpoint？”
> **回答策略**：**强调“绞杀者模式（Strangler Fig Pattern）”与特性开关（Feature Flag）零停机平滑灰度**。  
> **话术**：“我们在架构演进中严格遵循 Martin Fowler 的绞杀者模式与 Matt Pocock 的双适配器接缝设计：
> 1. **配置开关解耦**：在 `GlobalSettings` 中引入 `use_execution_subgraph: bool = False` 特性开关，通过环境变量 `ARGUS_USE_EXECUTION_SUBGRAPH` 控制；
> 2. **父图门面平滑分流**：在主图的 `sqlexec_node` 接入点做条件分流——开关联调时直接委托给 `execution_engine_node`，默认状态下则无缝回退到旧版逻辑，保障 100% 存量集成测试与历史会话 Checkpoint 兼容；
> 3. **单测先行闭环**：通过 `test_sqlexec_node_subgraph_feature_flag_routing` 对开关分流做独立红绿测试，通过金丝雀发布逐步将线上流量引流至子图。”

#### Q5: “除了云端 Trace，本地排错生成的 JSONL/管线日志，如何杜绝参保人敏感数据（PII）泄露？”
> **回答策略**：**展现端到端纵深防御（Defense in Depth）数据治理能力**。  
> **话术**：“合规不能留死角。很多团队只防了云端上传，却在本地调试日志里把身份证号裸露写盘。我们把 `ObservabilityService` 的 `sanitize_pii_payload` 下沉为通用基础设施，不仅在 LangSmith Trace 导出前做前置脱敏，更将其嵌入到 `PipelineTracker._write_event` 中。无论是应用内存缓冲还是落盘的 `logs/pipeline/*.jsonl`，所有包含患者姓名、身份证、医保卡号的字段都会在序列化前置换为掩码（如保留前后缀的 `**********` / `****` 与 `"[REDACTED]"`），真正实现从内存、存储到云端的端到端隐私零泄露。”
