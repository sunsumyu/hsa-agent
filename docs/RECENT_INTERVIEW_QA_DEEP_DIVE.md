# Argus-Agent 近期实战面试高频真题与架构权衡深度复盘

> 本文档汇总近期真实技术面试中被高频追问的 **8 大核心架构与工程落地问题**，所有结论均严格对齐当前仓库真实源码实现，可直接作为面试深挖应对指南。
>
> 🔗 返回总索引：[docs/README.md](file:///f:/chain/argus-agent/docs/README.md)

---

## 目录

- [Q1. 三层意图识别（正则 → 训练小模型 → 大模型）中，为什么小模型会产生偏移？怎么解决？](#q1-三层意图识别正则--训练小模型--大模型中为什么小模型会产生偏移怎么解决)
- [Q2. 为什么不用 LangChain 的 `ModelRequest` 中间件？](#q2-为什么不用-langchain-的-modelrequest-中间件)
- [Q3. 向量库为什么设计 `Milvus / Qdrant / FAISS` 三后端工厂？各自解决什么场景？](#q3-向量库为什么设计-milvus--qdrant--faiss-三后端工厂各自解决什么场景)
- [Q4. Rerank API 调用的是哪家？为什么选 `BAAI/bge-reranker-v2-m3`？挂了怎么办？](#q4-rerank-api-调用的是哪家为什么选-baaibge-reranker-v2-m3挂了怎么办)
- [Q5. SDD（规范驱动）和 TDD（测试驱动）在 AI 研发中到底怎么做？不是告诉 AI 一声就行吗？](#q5-sdd规范驱动和-tdd测试驱动在-ai-研发中到底怎么做不是告诉-ai-一声就行吗)
- [Q6. 除了用 LangGraph，有没有想过自己从零手写 Agent？应该怎么设计？](#q6-除了用-langgraph有没有想过自己从零手写-agent应该怎么设计)
- [Q7. 为什么多轮对话会丢 `reasoning_content` 报 400？OpenAI / Claude / 豆包的推理协议有什么区别？](#q7-为什么多轮对话会丢-reasoning_content-报-400openai--claude--豆包的推理协议有什么区别)
- [Q8. ⭐【重点标记｜待深挖】Planner 为什么要同时拆出 `methodology`、`business_scope` 和 `tasks`？和下游怎么流转？](#q8-重点标记待深挖planner-为什么要同时拆出-methodologybusiness_scope-和-tasks和下游怎么流转)

---

## Q1. 三层意图识别（正则 → 训练小模型 → 大模型）中，为什么小模型会产生偏移？怎么解决？

### 1. 本项目的真实意图识别链路
本项目**未采用微调分类小模型**，而是采用无训练漂移包袱的四级漏斗：
1. **L1 对话轮次分流与指代展开**：[coreference_rewriter.py](file:///f:/chain/argus-agent/app/core/context/coreference_rewriter.py) 区分 `QUERY / SYNTHESIS / RECALL / NOTE / CHITCHAT`，并展开“上述/其中/该机构”等指代词。
2. **L2 已知规则短路与算力档位分流**：[fast_router.py](file:///f:/chain/argus-agent/domains/hsa/skills/federated/fast_router.py) 命中 `KNOWN_RULE / KNOWN_ALGO` 直接跳过 LLM 调用算子；未命中则按复杂度分配 `LIGHT / HEAVY` 模型档位。
3. **L3 统计形态与领域原型锁定**：[query_classifier.py](file:///f:/chain/argus-agent/app/core/query_classifier.py) + [audit_intent_planner.py](file:///f:/chain/argus-agent/domains/hsa/planning/audit_intent_planner.py) + [funnel.py](file:///f:/chain/argus-agent/domains/hsa/context/funnel.py) 锁定 `AuditSubject`、`ViolationFeature` 与 9 大 `AuditArchetype`。
4. **L4 深度规划兜底**：[planner_agent.py](file:///f:/chain/argus-agent/domains/hsa/agents/planner_agent.py) + Gate 1 意图一致性校验。

### 2. 传统“正则 → 微调小模型 → 大模型”中小模型偏移的 4 大根因
1. **漏斗选择偏差（Selection Bias / Covariate Shift）**：第一层正则把最标准、高频的样本全截走了，流向第二层小模型的全是**口语化、错别字、跨边界的残差难样本**。若小模型用“全量历史数据”训练，线上却只吃“正则漏下来的残差分布”，训练与推理分布天然错位。
2. **伪标签滚雪球与概念漂移（Concept Drift）**：直接拿大模型线上输出回流微调小模型而未做清洗，或第一层正则规则调整后旧标注口径未同步，导致错误自我强化。
3. **类别先验偏移与伪相关（Prior Shift & Spurious Correlation）**：高频意图占 70%，小模型遇到生僻药名/新医院名（OOV）时倾向往高频大类盲猜；或因训练集中“某医院”常与“排名”共现而学歪。
4. **置信度未校准（Softmax Overconfidence）**：交叉熵训练的小分类器面对分布外样本（OOD）依然会输出 `0.9+` 假高分，导致未能触发向第三层大模型的兜底转交。

### 3. 工程与算法解决方案
1. **残差分布对齐训练**：专门收集**穿透第一层正则后的真实线上残差流量**构建训练集与验证集，并对边界难例过采样。
2. **前置归一化（Pre-Normalization / Delexicalization）**：
   - 进小模型前先做**指代展开**（把`那家医院上个月呢？`还原为完整独立句）与**实体槽位脱敏**（把具体医院、时间、药品替换为 `[HOSP]`、`[TIME]`、`[DRUG]`，原始值放旁路字典供下游 SQL 还原）。
   - **收益**：彻底屏蔽新药/新机构 OOV 干扰、斩断实体伪相关、大幅压缩输入特征空间（注意保留影响意图的细粒度槽位，如区分 `[HOSP]` 与 `[PHARMACY]`）。
3. **温度缩放校准 + 双指标拒识兜底**：对小模型做 Temperature Scaling 校准概率；同时检查 `top1_score > T` 与 **`top1 - top2 > margin`** 及特征空间距离，一旦模棱两可立即拒识（`ABSTAIN`）交由大模型兜底。
4. **架构级替代**：若业务意图频繁变动，改用 **“规则 + 向量 Few-Shot 示例检索 + 轻量通用 LLM（Flash/7B）”**，增删示例库即可热更新，免去频繁重训。

[↑ 返回目录](#目录)

---

## Q2. 为什么不用 LangChain 的 `ModelRequest` 中间件？

1. **框架版本客观事实**：[requirements.txt](file:///f:/chain/argus-agent/requirements.txt) 锁定 `langchain==0.3.*` 与 `langgraph==0.2.*`。`ModelRequest`（`langchain.agents.middleware.ModelRequest`）是 LangChain 1.x 为 `create_agent` 中间件钩子引入的对象，在 `0.3.x` 中不存在。
2. **架构范式差异**：`ModelRequest` 是为了给 `create_agent` **单一黑盒 ReAct 循环**做切片劫持（动态改模型/Prompt/工具）而设计的；而本项目采用**显式多节点 `StateGraph` 状态机**（[agent_graph.py](file:///f:/chain/argus-agent/domains/hsa/orchestration/agent_graph.py)），节点职责物理隔离、状态通过强类型 `AuditState` 显式交接，无需靠黑盒中间件半路改包。
3. **横切能力已由独立深模块收口**：动态选模与档位映射、GSSC 记忆注入、多端点容灾熔断、Token 计费与 Langfuse 追踪，已统一封装在 [llm_provider.py](file:///f:/chain/argus-agent/app/core/llm_provider.py) 与 `app/infra/` 模型池体系中，解耦度更高。

[↑ 返回目录](#目录)

---

## Q3. 向量库为什么设计 `Milvus / Qdrant / FAISS` 三后端工厂？各自解决什么场景？

> 代码实况：[vector_adapter_factory.py](file:///f:/chain/argus-agent/app/core/memory/vector_adapter_factory.py) 通过环境变量 `VECTOR_STORE_BACKEND` 统一路由 **`Milvus`（分布式稠密+稀疏混合检索）**、**`Qdrant`（轻量云原生/单二进制过滤）** 与 **`FAISS`（进程内零依赖兜底）**，并在远端握手异常时自动容灾回退至本地 `FAISS`。

1. **生产级混合检索主力（`Milvus`）**：在 [milvus_vector_adapter.py](file:///f:/chain/argus-agent/app/core/memory/milvus_vector_adapter.py) 中落地双向量 Schema——`dense_vector`（`HNSW/COSINE`）+ `sparse_vector`（`SPARSE_INVERTED_INDEX/IP`，由本地确定性哈希 BM25 [sparse_embedding.py](file:///f:/chain/argus-agent/app/core/memory/sparse_embedding.py) 生成，零外部模型下载依赖）；服务端通过 `AnnSearchRequest` + `RRFRanker`（或 `WeightedRanker`）做稠密+稀疏原生融合，应用层支持 `k×3` 超采后交由 `Cross-Encoder` 精排。
2. **中等规模与轻量私有化选型（`Qdrant`）**：[qdrant_vector_adapter.py](file:///f:/chain/argus-agent/app/core/memory/qdrant_vector_adapter.py) 基于 Rust 单二进制部署，无需维护 etcd + MinIO，适合十万级以内法规/经验切片且强依赖动态 JSON Payload 标量过滤的轻量交付环境。
3. **开发单测与断网容灾底线（`FAISS`）**：[faiss_vector_adapter.py](file:///f:/chain/argus-agent/app/core/memory/faiss_vector_adapter.py) 纯进程内运行；当 `Milvus` 或 `Qdrant` 集群抖动、未就绪或跑离线 CI 单测时，`get_vector_adapter()` 自动无缝降级至本地 `FAISS`，保障系统高可用与离线测试零外部依赖。

[↑ 返回目录](#目录)

---

## Q4. Rerank API 调用的是哪家？为什么选 `BAAI/bge-reranker-v2-m3`？挂了怎么办？

- **代码落点**：[rag_fusion_ranker.py](file:///f:/chain/argus-agent/app/core/rag/rag_fusion_ranker.py)（`rerank_hits_with_api_or_fallback`）
- **厂商与模型出处**：
  - 模型 **`BAAI/bge-reranker-v2-m3`** 由**北京智源人工智能研究院（BAAI）**开源发布，采用 **Apache 2.0** 协议（支持政务/商业免费私有化部署）。
  - 公有云研发环境对接 **SiliconFlow（硅基流动）** 的标准 `/v1/rerank` 接口；通过环境变量 `RERANK_API_URL` / `RERANK_MODEL` 解耦，兼容 Jina、阿里云百炼，交付医保局内网时可直接指向 **vLLM / Xinference** 自建同款模型服务，**零代码改动**。
- **选型理由**：中文医疗政策交叉语义理解强，且支持 **8192 tokens 长上下文**（避免带章节面包屑的长政策条款或 Markdown 价目表被 512 窗口截断）。
- **高可用兜底**：粗排先经 `BM25 + Dense -> RRF (k=60)` 控量截取候选池（`max(limit*2, 20)`）再送精排，并设置 **`0.5s` 硬超时熔断**；一旦未配置、超时或限流，立即自动降级回 RRF 排序结果，绝不阻塞主链路。

[↑ 返回目录](#目录)

---

## Q5. SDD（规范驱动）和 TDD（测试驱动）在 AI 研发中到底怎么做？不是告诉 AI 一声就行吗？

只口头让 AI 用 SDD/TDD，AI 极易**先写代码再凑永绿假测试**、**为过测试偷改断言**或**遇阻擅自篡改需求**。本项目通过 4 步硬流程给 AI 套上工程缰绳：

1. **SDD 先立契约再动代码**：在 [CONTEXT.md](file:///f:/chain/argus-agent/CONTEXT.md) 锁定领域不变量（如主客体正向筛选、9 类恒假拦截、单行伪排除禁令），在 [docs/superpowers/specs/](file:///f:/chain/argus-agent/docs/superpowers/specs) 产出技术规格书并拆解实施计划 `plans/`。
2. **TDD 红灯阶段（必须亲眼见红）**：先依据 Spec 编写 `tests/unit/**/*_red.py` 测试文件（不写业务实现），运行 `pytest` **确认真实报红（`FAILED`）**，证明测试具备真实拦截力。
3. **TDD 绿灯阶段（严禁削足适履）**：编写最小业务实现使红灯变绿，期间严禁为了过测试删改或弱化测试断言；若实现受阻则回溯修正 Spec。
4. **测试护航重构与 CI 门禁**：抽离深模块、清理反向依赖后，跑全量 `pytest tests/unit/`（1250+ 用例）与 `.github/workflows/quality_gate.yml` 确保零回归。

[↑ 返回目录](#目录)

---

## Q6. 除了用 LangGraph，有没有想过自己从零手写 Agent？应该怎么设计？

本项目已将模型供应（`LLMProvider`）、路由决策（`graph_route_coordinator`）、门禁（`QualityGate`）、记忆与工具引擎全部写成了**不依赖 LangGraph 的纯 Python 深模块**；若彻底拿掉 LangGraph 手写生产级引擎，核心是实现 **“带持久化快照的有向图状态机 + 安全工具运行时”** 五大模块：

1. **状态机调度引擎（`StateMachineRunner`）**：统一节点协议 `async def node(state, ctx) -> StatePatch`，通过路由表计算下一跳，并在引擎层硬编码 `max_steps` 与 `max_retries` 刚性熔断防死循环。
2. **强类型黑板状态与 Reducer（`Typed State`）**：分离业务事实区、控制流区与消息区，支持字段级覆盖或只追加（Append-only + 滑动压缩）合并策略。
3. **持久化快照与非阻塞挂起（`Checkpointer & Interrupt`）**：每步结束后按 `(thread_id, step_id)` 序列化落盘至 SQLite/PostgreSQL；遇高风险审批时登记 `task_pool`、置为 `SUSPENDED` 并立即释放线程，待回调 `resume(thread_id, feedback)` 原地恢复。
4. **工具运行时与双端钩子（`Tool Runtime`）**：按节点做工具白名单剪枝，挂载 `Pre-Hook`（Pydantic 校验 + `sqlglot` AST 安全门禁）与 `Post-Hook`（脱敏、超长截断宏观保全、空集诊断）。
5. **统一模型层与异步事件总线（`LLMProvider & SSE EventBus`）**：封装大小模型路由与多端点熔断，节点进出时向 `asyncio.Queue` 投递事件驱动前端 SSE 实时渲染。

[↑ 返回目录](#目录)

---

## Q7. 为什么多轮对话会丢 `reasoning_content` 报 400？OpenAI / Claude / 豆包的推理协议有什么区别？

1. **丢失与报错根因（非故意省 Token）**：
   - 标准 OpenAI Chat 协议的 `assistant` 消息无 `reasoning_content` 字段，LangChain 0.3 反序列化、Checkpoint 存取或由 Python 模板直接拼装 `AIMessage` 时天然不包含该字段。
   - 而火山引擎/豆包 Thinking Mode 服务端强制校验历史中所有 `role="assistant"` 消息必须带非空 `reasoning_content`，否则直接返回 `400 InvalidParameter`。
2. **三大厂商推理协议横向对比**：
   - **OpenAI Chat API**：不返回推理明文（仅计 `reasoning_tokens`），多轮无需回传；**Responses API** 则拆分为独立的 `type: "reasoning"`（摘要/加密块）与 `type: "message"` 项。
   - **Anthropic Claude**：在 `content` 数组内拆分为带 `signature` 签名的 `type: "thinking"` 块与 `type: "text"` 块。
   - **DeepSeek / 火山豆包**：在 `message` 上外挂同级非标字段 `reasoning_content`（DeepSeek 允许下一轮省略，火山豆包强制校验非空）。
3. **本项目的绕过与净化方案**：[message_sanitizer.py](file:///f:/chain/argus-agent/app/core/memory/message_sanitizer.py) 中的 `sanitize_for_thinking_mode` 将历史中缺失思考链的 `AIMessage` 安全转写为带 `[Agent历史分析结果]` 标签的 `HumanMessage`，既彻底规避 400 报错，又省去了回传数千字旧思考链的 Token 开销。

[↑ 返回目录](#目录)

---

## Q8. ⭐【重点标记｜待深挖】Planner 为什么要同时拆出 `methodology`、`business_scope` 和 `tasks`？和下游怎么流转？

> [!IMPORTANT]
> **【重点标注｜核心高频考点】** 本节涉及 **Planner 三级漏斗规划**、**双态输出（对内给 Coder / 对外给用户）** 与 **上下文防膨胀（`max_tokens=600` + `methodology[:300]` + `tasks[:3]`）**。面试官追问“复杂问题怎么防止大模型写 SQL 跑偏、又怎么避免把内部表名泄露给用户”时，直接用本节作答。

### 1. 一句话分清三个产物

| 字段 | 英文/代码名 | 面向谁 | 大白话作用 |
| :--- | :--- | :--- | :--- |
| **解题思路（技术口径）** | `methodology` | 写 SQL 的 **Coder** / 校验门禁 | 告诉下游“查哪张表、按什么字段筛选/分组、用什么统计口径” |
| **口径说明（业务版）** | `business_scope` | **普通业务用户**（报告展示） | 由 `sanitize_methodology_for_business()` 自动把 `fqz_*` 表名、`SUM/COUNT` 等术语翻译成纯中文口径 |
| **执行步骤清单** | `tasks` | **Coder** / **经验池检索键** | 把思路拆成 1~3 条具体可执行的动作步骤（最多保留 `tasks[:3]`） |

### 2. 真实代码流转链路（4 步闭环）

1. **三级漏斗决策**（[planner_agent.py](file:///f:/chain/argus-agent/domains/hsa/agents/planner_agent.py#L42-L115)）：
   - L1 查动作语义缓存（`evaluate_action_cache`）→ 命中直接复用历史 `(tasks, methodology, sql)`；
   - L2 查快速路由规则（[routing_rules.yaml](file:///f:/chain/argus-agent/domains/hsa/configs/routing_rules.yaml) + [fast_route_matcher.py](file:///f:/chain/argus-agent/domains/hsa/skills/federated/fast_route_matcher.py#L84-L100)）→ 命中即用 `f"使用 audit_medical_rule 工具，规则ID: {route.target_id}"` 短路（零 LLM）；
   - L3 动态 LLM 规划 → 前两关都未命中时，调用 `llm_provider.chat(..., max_tokens=600)` 生成结构化规划。
2. **双态解析与技术词净化**（[planner_evaluator.py](file:///f:/chain/argus-agent/domains/hsa/agents/planner_evaluator.py#L99-L175)）：
   - `parse_planner_dual_response()` 用正则切分 `### BUSINESS_SCOPE`、`### METHODOLOGY`、`### TASKS`；
   - 若模型未显式输出 `BUSINESS_SCOPE`，则自动调用 `sanitize_methodology_for_business()` 把 `methodology` 中的 SQL 函数（`SUM`→`合计`、`COUNT`→`计数`）、`fqz_*` 表名和反引号列名映射为中文业务表述。
3. **上下文瘦身交接**（[planner_context_assembler.py](file:///f:/chain/argus-agent/domains/hsa/agents/planner_context_assembler.py#L145-L154)）：
   - `format_compact_plan_message(methodology, tasks)` 只把 **`methodology[:300]`** 和 **`tasks[:3]`** 打包成一条紧凑的 `AIMessage`，隔离掉 Planner 的长推理过程，防止下游 Coder 上下文滚雪球。
4. **经验沉淀复用**（[consolidator_agent.py](file:///f:/chain/argus-agent/domains/hsa/agents/consolidator_agent.py#L56-L134)）：
   - 审计闭环成功后，`tasks` 与 `sql` 配对写入黄金经验池（作为下次 Few-shot 的检索键），`(user_input, sql, tasks, methodology)` 一并写入动作缓存与情景记忆。

### 3. 面试高频追问与标准答法

- **追问 1：为什么不直接让大模型一步写出 SQL，非要先拆 `methodology` 和 `tasks`？**
  - **答**：开放式复杂审计问题直接生成 SQL 容易出现**口径漂移、漏过滤条件、重复汇总**；先由 Planner 产出受限长度的 `methodology`（锁定统计口径）和 `tasks[:3]`（限定动作步骤），相当于把“思考规划”和“代码生成”解耦（Plan-and-Execute），同时把技术口径与面向用户的 `business_scope` 分离，兼顾准确率与可读性/防泄露。
- **追问 2：为什么要截断成 `max_tokens=600`、`methodology[:300]` 和 `tasks[:3]`？**
  - **答**：防止 Planner 输出数千字“小作文”污染下游 Coder 的 Prompt 窗口（降低幻觉与 Token 成本），倒逼规划只保留核心口径与关键步骤。
- **追问 3：你觉得 `[:300]` / `[:3]` 直接砍会有什么风险？项目怎么优化的？**（加分项，已落地）
  - **答**：按字符下标硬砍可能把关键过滤条件从半句话劈断，且悄悄截断不易察觉。本项目已在 [planner_context_assembler.py](file:///f:/chain/argus-agent/domains/hsa/agents/planner_context_assembler.py) 中升级为 `_truncate_at_boundary()`：未超长原样透传；超长时优先在句界（`。`、`；`、`;`、换行）处截断并记录 `logger.warning` 告警，同时在 [planner_agent.py](file:///f:/chain/argus-agent/domains/hsa/agents/planner_agent.py) 中接回 `parse_planner_dual_response()`，打通面向用户的 `business_scope` 状态流。

[↑ 返回目录](#目录)

[↑ 返回目录](#目录)
