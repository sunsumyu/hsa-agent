# Argus-Agent「类到类连线图」逐线白话精讲

> 这份文档是专门配套下面两张图使用的「说明书」：
> - 交互式可点选高亮图谱：[argus_class_connection_graph.html](file:///C:/Users/Aren/.gemini/antigravity/brain/083e223c-b480-4f61-b667-79e00d405d55/argus_class_connection_graph.html)
> - 静态类连线总图与架构参考：[CLASS_DIAGRAM_AND_CODE_WALKTHROUGH.md](file:///f:/chain/argus-agent/docs/CLASS_DIAGRAM_AND_CODE_WALKTHROUGH.md)
>
> **阅读建议**：不要一上来死抠每个类里的代码细节。先看第一章建立“公司分工”直觉，再跟着第二章的两条真实请求走完图里的每一根箭头，最后把第三章当成字典，图上看到哪个类不明白就查哪个类。

---

## 一、30 秒建立全局直觉（把 39 个类翻译成 6 个岗位）

你可以把 Argus-Agent 想象成一家**高度严谨的医保审计事务所**。图里的 **39 个核心类、48 条连线**，其实只干了 6 件事：

1. **前台接待组（接入与流式层，4 个类）**：负责接听客户电话（HTTP 请求）、把后台处理进度实时播报给前端（SSE 流式帧）、断线时帮忙补放错过的播报、出故障时优雅道歉。
2. **总调度台（编排与前置对齐，5 个类）**：先听懂客户那句含糊的口语到底在问什么（指代消解 + 医学编码对齐），再决定这单生意交给“普通单兵（L1）”还是“多专家会审组（L2）”，然后按状态机流程一棒接一棒往下传。
3. **一线干活专家组（L1 单专家 4 个类 + L2 多专家 4 个类）**：
   - **L1 普通单兵**：规划员拆任务 → 执行员写 SQL 查数 →（写错了就让质检反思员诊断重写）→ 固化员把成功经验存进错题/经验本。
   - **L2 专家会审组**：遇到团伙欺诈或全面飞检，图谱侦探先去 Neo4j 抓嫌疑团伙，数仓并发池分头写 SQL 核算金额，临床法规盲审员最后复核“有没有误杀合法肿瘤/急诊病人”，不对就打回重算。
4. **安检门与查数车间（工具与安全门禁，9 个类）**：大模型写的 SQL 绝对不能直接丢给数据库跑，必须先过“意图/语义/结果”三道质量门禁（`QualityGate`），再进 `ToolEngine` 经过 `SQLGuardian` 的 11 步 AST 静态安检、表名纠偏和租户隔离，最后才由 `ClickHouseAdapter` 真正查库。
5. **财务核账与报告打印室（对账渲染，3 个类）**：**绝不让大模型心算金额和笔数**！由确定性 Python 代码直接把查出来的明细行核算出真实笔数和金额，再套进五章节模板渲染出报告。
6. **电力调度与档案室（算力路由、记忆与底层存储，10 个类）**：统一管理所有大模型调用（`LLMProvider`）、哪个模型限流/挂了就自动切换备用节点、顺便把历史对话和审计经验存在四层记忆库里。

---

## 二、拿两条真实请求，带你按顺序走完图里的每一根线

### 案例 A：L1 常规审计主线

> **用户提问**：`"排查 2024 年男性参保人开具妇科药品的违规笔数与总金额"`

沿着图上从左到右的箭头，请求会依次走过以下 10 步：

| 顺序 | 图上连线（出发类 → 目标类） | 调用关键方法 | 这一步干了什么（输入 → 输出） |
| :--- | :--- | :--- | :--- |
| **1** | `ChatStreamCoordinator` → `SessionStore` & `AgentGraph` | `coordinate_stream()` → `record_turn()` / `astream_events()` | 接待 `/api/chat` 请求，记录本轮会话并加锁防重复点击，启动 LangGraph 主图流式推演；`StreamReplayBuffer` 在旁缓存每个 SSE 帧以备断线重连。 |
| **2** | `AgentGraph` → `ContextualQueryRewriter` → `SemanticFunnel` | `aligner_node()` → `resolve_coreference()` / `execute_alignment_flow()` | 主图先走 `ALIGNER` 节点：先把提问补全（如果用户问“其中金额最大的”，就展开成完整命题），再用语义漏斗匹配业务术语、ICD-10 范围；`AuditState` 记录下对齐结果。 |
| **3** | `AgentGraph` → `DynamicSupervisor` | `classify_execution_plan()` / `plan()` | 判断这只是一个单表/单维度的常规排查，定级为 `L1_SOLO_SQL`（不唤醒 L2 多专家），把状态交给 `PLANNER`。 |
| **4** | `AgentGraph` → `AuditPlannerAgent` → `QualityGate` & `LLMProvider` | `plan()` → `validate_intent()` | 规划员先查缓存和快路规则；未命中则调 `LLMProvider` 拆解出 `tasks`（任务清单）和 `methodology`（核查口径），随后过 `QualityGate`（Gate 1 意图对齐校验）。 |
| **5** | `AgentGraph` → `AuditCoderAgent` → `LLMProvider` & `QualityGate` | `execute()` → `chat()` / `validate_sql_semantics()` | 执行员结合权限拿到工具白名单，让大模型生成 ClickHouse SQL；执行前先过 `QualityGate`（Gate 2：检查原型规则如是否错用 `LIMIT`、是否漏了 `GROUP BY`）。 |
| **6** | `AuditCoderAgent` → `ToolEngine` → `SchemaGrounder` → `SQLGuardian` | `ToolEngine.execute()` → `ground_sql()` → `SQLGuardian.validate_sql()` | SQL 交给工具引擎：`SchemaGrounder` 把别名重写为真实物理表 `fqz_fymx_test`；`SQLGuardian` 串联 `SQLInjectionGuard`（防注入）、`SQLASTSecurityAuditor`（表白名单 + 禁写 DDL + 注入租户条件）、`ContradictionDetector`（拦截恒假条件）、`ClickHouseDialectHealer`（修复 MySQL 习惯写法）。 |
| **7** | `ToolEngine` → `ClickHouseAdapter` | `query()` | 安检全部放行！物理查询 ClickHouse，返回真实明细行并生成 SHA-256 证据指纹；返回 `AuditCoderAgent` 后再过 Gate 3（`validate_result_matching`）核对列粒度。 |
| **8** | *(分支)* `AgentGraph` → `AuditReflectionAgent` → `LLMProvider` | `reflect()` | **只有第 5~7 步报错或 Gate 拦截时才走这条线**：反思员诊断为什么错（字段不对还是逻辑错），生成纠偏建议并回到规划员或执行员重来（最多 1 次防止死循环）。 |
| **9** | `AgentGraph` → `AuditConsolidatorAgent` → `MemoryHub` | `consolidate()` → `persist_payload()` | 取证成功后，固化员先用 AST 门禁确认 SQL 没毒，然后把 `(问题, 任务, SQL)` 存进 `MemoryHub` 的情景记忆与动作缓存，下次同类问题秒级命中。 |
| **10** | `AgentGraph` → `AuditReportRenderer` → `AuditMetricEvaluator` & `PrecisionBooster` | `render()` → `extract_totals()` / `verify_semantic_alignment()` | `AuditMetricEvaluator` 用确定性代码直接算出真实违规笔数和金额；`AuditReportRenderer` 拼出五章节报告，调 `PrecisionBooster` 核验报告文字没有偏离 SQL，最后经 `_LangGraphEventTranslator` 推给前端。 |

---

### 案例 B：L2 异构多专家协同主线

> **用户提问**：`"排查参保人共享手机号的欺诈团伙，并剔除肿瘤等临床合理用药豁免"`

同样走完第 1~2 步（接待 + `ALIGNER` 对齐）后，箭头会从 `AgentGraph` 分叉进入 **L2 轨道**：

| 顺序 | 图上连线（出发类 → 目标类） | 调用关键方法 | 这一步干了什么 |
| :--- | :--- | :--- | :--- |
| **1** | `AgentGraph` → `DynamicSupervisor` | `classify_execution_plan()` / `plan()` | 识别到“团伙/共享手机 + 剔除临床豁免”关键词，判定为 `L2_MULTI_AGENT`，设置 `requires_graph=True`、`requires_policy_review=True`，生成多专家 `OrchestrationPlan`。 |
| **2** | `AgentGraph` → `MultiAgentHubOrchestrator` | `execute_hub()` | 启用 `CompensationScope` 事务保护罩（确保临时表一定会回收、图库挂了会明确披露降级），按 3 个阶段指挥三位异构专员。 |
| **3** | `MultiAgentHubOrchestrator` → `GraphDetectiveSubagent` → `Neo4jManager` | `investigate()` → `execute_cypher()` | 图谱侦探**看不到任何关系表 Schema**，专心调 `LLMProvider` 写 Cypher 查 Neo4j 共享手机号团伙，把嫌疑人 `psn_no` 侧载成 ClickHouse 临时表（如果 Neo4j 离线，自动标记 `degraded_to_relational=True`）。 |
| **4** | `MultiAgentHubOrchestrator` → `SQLAuditorSubagent` → `AuditCoderAgent` & `AuditMetricEvaluator` | `run_parallel()` → `run_subtask()` | 并发数仓专员池给每个子维度分配隔离的子状态栈，把图谱临时表 `INNER JOIN` 指令塞给 `AuditCoderAgent` 去走完整安检和查库，再用 `AuditMetricEvaluator` 算出该维度精确笔数和金额。 |
| **5** | `MultiAgentHubOrchestrator` → `PolicyReviewerSubagent` → `LLMProvider` | `review()` → `build_blind_review_messages()` | 盲审专员**看不到前面怎么写的 SQL**，只看取证摘要和样本，核查法规库后判断是否误伤肿瘤/急诊合理用药。 |
| **6** | *(循环打回)* `PolicyReviewerSubagent` → `MultiAgentHubOrchestrator` → `SQLAuditorSubagent` | `_run_review_and_revision_loop()` | 若盲审给出 `REVISE` 和具体剔除条件（`exclusion_criteria`），中枢会把剔除条件塞回 `SQLAuditorSubagent` 重跑 SQL，重算后再交终审锁定。 |
| **7** | `MultiAgentHubOrchestrator` → `AuditConsolidatorAgent` → `AuditReportRenderer` | `consolidate()` → `render()` | `CompensationScope` 退出自动删掉 ClickHouse 临时表；合并多维度结果与法规引文台账，交由 `AuditReportRenderer` 渲染最终报告（多 SQL 任务会自动跳过单条动作缓存防止覆盖全维语义）。 |

---

## 三、按图上 5 个区域逐类拆解（39 个类全覆盖）

### 区域 1：接入与流式层（图最左侧第 1 列）

1. **`StreamReplayBuffer`**（[stream_replay_buffer.py](file:///f:/chain/argus-agent/app/api/stream_replay_buffer.py)）
   - **大白话职责**：SSE 断线重连“录像机”，把后台生成的每个流式事件编号存进环形缓冲区。
   - **核心方法**：`start_stream()`、`subscribe()`、`get_handle()`、`prune_expired()`。
   - **连线去向**：`StreamReplayBuffer ──[断线订阅续传]──> ChatStreamCoordinator`。当用户刷新页面或网络抖动带 `Last-Event-ID` 重连时，直接从断点继续推流。
   - **去掉它的问题**：长时间复杂审计一旦前端断网，任务白跑且无法恢复进度显示。

2. **`ChatStreamCoordinator`**（[chat_stream_coordinator.py](file:///f:/chain/argus-agent/app/api/chat_stream_coordinator.py)）
   - **大白话职责**：审计对话的“总调度大管家”，接收 API 请求并控制整个流式生命周期。
   - **核心方法**：`coordinate_stream()`。
   - **连线去向**：
     - `──[翻译SSE帧]──> _LangGraphEventTranslator`：把图里内部事件变成前端能看懂的数据包；
     - `──[异常熔断]──> StreamCircuitBreaker`：出异常时生成友好的降级提示；
     - `──[持久化会话]──> SessionStore`：把本轮问答写入会话数据库；
     - `──[astream_events驱动]──> AgentGraph`：真正把请求喂给 LangGraph 主图执行。
   - **去掉它的问题**：API 路由层会塞满流锁、事件解析、历史保存和异常处理逻辑，变成一团乱麻。

3. **`_LangGraphEventTranslator`**（[chat_event_translator.py](file:///f:/chain/argus-agent/app/api/chat_event_translator.py)）
   - **大白话职责**：内部事件到前端协议的“同声传译官”。
   - **核心方法**：`translate()`、`_handle_chat_model_stream()`、`_handle_tool_event()`、`_handle_chain_end()`。
   - **连线去向**：被 `ChatStreamCoordinator` 调用，产出带来源级别的 `OutboundItem`，统一交由 `app/api/egress/` 的 `EgressGate` 过滤与渲染。
   - **设计核心**：**只把可交付节点（如 `REPORTER`）输出当成正式回复气泡**，其余内部节点思考过程（`REASONING` / `NODE_INTERMEDIATE`）由 `EgressGate` 按受众隔离并折叠为内部思考帧，保证前端界面干净。

4. **`StreamCircuitBreaker`**（[stream_circuit_breaker.py](file:///f:/chain/argus-agent/app/api/stream_circuit_breaker.py)）
   - **大白话职责**：流式链路“保险丝”，识别 403 配额耗尽、Token 溢出或模型不存在等报错。
   - **核心方法**：`classify_and_render()`。
   - **连线去向**：被 `ChatStreamCoordinator` 在 `except` 兜底块中调用，触发黑名单熔断并输出人类可读的告警文案。

---

### 区域 2：主图编排与前置对齐（图第 2 列）

5. **`AgentGraph`**（[agent_graph.py](file:///f:/chain/argus-agent/domains/hsa/orchestration/agent_graph.py)）
   - **大白话职责**：整个系统唯一的主干“神经中枢”，定义 8 个节点和它们之间的跳转规则。
   - **核心方法**：`compile()`、`get_graph_executor()`，以及模块内各节点函数 `aligner_node()`、`planner_node()`、`sqlexec_node()`、`critic_node()`、`multi_agent_hub_node()`、`consolidator_node()`、`reporter_node()`。
   - **连线去向**：
     - `──[读写三层状态]──> AuditState`
     - `──[ALIGNER指代消解]──> ContextualQueryRewriter`、`──[ALIGNER语义漏斗]──> SemanticFunnel`、`──[L1/L2定级]──> DynamicSupervisor`
     - `──[L1节点委托]──> AuditPlannerAgent / AuditCoderAgent / AuditReflectionAgent / AuditConsolidatorAgent / AuditReportRenderer`
     - `──[L2中枢委托]──> MultiAgentHubOrchestrator`

6. **`AuditState`**（[state.py](file:///f:/chain/argus-agent/app/core/state.py) + [case_state.py](file:///f:/chain/argus-agent/domains/hsa/state/case_state.py)）
   - **大白话职责**：主图各节点之间传递信息的“公文包”（由 `WorkflowState`、`TaskArtifacts`、`AuditDomainContext` 三层 `TypedDict` 组合）。
   - **核心设计**：不同字段带不同的合并策略（`reducer`）：消息列表会自动裁剪去重，`sql_history` 采用非空覆写防止丢历史，`metadata` 采用字典浅合并。
   - **连线关系**：被 `AgentGraph` 全程读写。

7. **`ContextualQueryRewriter`**（[coreference_rewriter.py](file:///f:/chain/argus-agent/app/core/context/coreference_rewriter.py)）
   - **大白话职责**：多轮追问时的“语境补全器”。
   - **核心方法**：`resolve_coreference()`、`needs_llm_coreference_fallback()`、`llm_fallback_rewrite()`、`classify_turn_type()`。
   - **连线关系**：在 `ALIGNER` 阶段被调用，把“上述记录里金额排前三的医院”改写成带上轮过滤条件的完整独立提问。

8. **`SemanticFunnel`**（[funnel.py](file:///f:/chain/argus-agent/domains/hsa/context/funnel.py)）
   - **大白话职责**：把口语医学词汇对齐到数据库硬编码的“翻译漏斗”。
   - **核心方法**：`execute_alignment_flow()`、`rewrite_intent()`、`align_medical_codes()`、`sideload_hospital_hierarchy()`。
   - **连线关系**：在 `ALIGNER` 阶段把“抗生素/基层医院”等业务词映射成 ICD-10 编码范围与机构层级临时表，提示后续生成准确 SQL。

9. **`DynamicSupervisor`**（[dynamic_supervisor.py](file:///f:/chain/argus-agent/domains/hsa/multi_agent/dynamic_supervisor.py)）
   - **大白话职责**：判断走 L1 单兵还是 L2 多专家的“任务分级台”。
   - **核心方法**：`plan()`、`plan_execution_hybrid()`、`needs_dynamic_dispatch()`。
   - **连线关系**：先走确定性规则分类（`tier_classifier`），只在遇到“同时排查、剔除特病”等复杂句式时才唤醒轻量 LLM 拆成最多 4 个并发子任务。

---

### 区域 3：L1 单专家 & L2 异构协同（图第 3 列）

10. **`AuditPlannerAgent`**（[planner_agent.py](file:///f:/chain/argus-agent/domains/hsa/agents/planner_agent.py)）
    - **大白话职责**：L1 战场的“作战参谋”，决定用缓存、快路规则还是自己想办法拆解步骤。
    - **核心方法**：`plan()`。
    - **连线去向**：`──[Gate1意图校验]──> QualityGate`；`──[动态规划推理]──> LLMProvider`。

11. **`AuditCoderAgent`**（[coder_agent.py](file:///f:/chain/argus-agent/domains/hsa/agents/coder_agent.py)）
    - **大白话职责**：核心“一线取证干将”，负责选工具、让大模型写 SQL、过门禁并安全拿回数据。
    - **核心方法**：`execute()`、`_resolve_coder_tools()`、`_invoke_tools_parallel()`、`_process_tool_results()`。
    - **连线去向**：`──[生成SQL]──> LLMProvider`；`──[Gate2/3校验]──> QualityGate`；`──[执行SQL与规则]──> ToolEngine`。
    - **关键保护**：即使后续微调超重试次数，只要前面已经有成功拿到的有效取证数据，会优先保全成果交付。

12. **`AuditReflectionAgent`**（[reflection_agent.py](file:///f:/chain/argus-agent/domains/hsa/agents/reflection_agent.py)）
    - **大白话职责**：L1 战场的“复盘教练 / 错题诊断员”。
    - **核心方法**：`reflect()`。
    - **连线去向**：`──[错误诊断推理]──> LLMProvider`。报错时分析原因产出 `[CRITIC 反馈]`；超重试上限触发逃生舱熔断。

13. **`AuditConsolidatorAgent`**（[consolidator_agent.py](file:///f:/chain/argus-agent/domains/hsa/agents/consolidator_agent.py)）
    - **大白话职责**：审计收尾的“经验归档员”。
    - **核心方法**：`consolidate()`、`persist_payload()`。
    - **连线去向**：`──[沉淀经验]──> MemoryHub`。先过经验防投毒校验，确认是单 SQL 成功闭环后才写入经验库与动作缓存。

14. **`MultiAgentHubOrchestrator`**（[hub_orchestrator.py](file:///f:/chain/argus-agent/domains/hsa/multi_agent/hub_orchestrator.py)）
    - **大白话职责**：L2 战场的“联合指挥官”，在 `CompensationScope` 事务保护下协调三个隔离专员。
    - **核心方法**：`execute_hub()`、`_run_graph_guarded()`、`_run_review_and_revision_loop()`。
    - **连线去向**：`──[1.图谱侦查]──> GraphDetectiveSubagent`、`──[2.并发数仓取证]──> SQLAuditorSubagent`、`──[3.盲审复核打回]──> PolicyReviewerSubagent`。

15. **`GraphDetectiveSubagent`**（[graph_detective_agent.py](file:///f:/chain/argus-agent/domains/hsa/multi_agent/graph_detective_agent.py)）
    - **大白话职责**：只认 Neo4j 图谱的“反欺诈关系侦探”。
    - **核心方法**：`investigate()`、`build_isolated_messages()`。
    - **连线去向**：`──[生成Cypher]──> LLMProvider`、`──[执行Cypher查环]──> Neo4jManager`。
    - **关键设计**：消息里彻底屏蔽关系表名，防止大模型把 SQL 和 Cypher 混写在一起；Neo4j 离线时精准识别并降级。

16. **`SQLAuditorSubagent`**（[sql_auditor_agent.py](file:///f:/chain/argus-agent/domains/hsa/multi_agent/sql_auditor_agent.py)）
    - **大白话职责**：L2 并发数仓核算的“外包调度池”，支持同时跑多个飞检维度而不串台。
    - **核心方法**：`run_subtask()`、`run_parallel()`。
    - **连线去向**：`──[隔离状态调用]──> AuditCoderAgent`、`──[核算子维度笔数金额]──> AuditMetricEvaluator`。

17. **`PolicyReviewerSubagent`**（[policy_reviewer_agent.py](file:///f:/chain/argus-agent/domains/hsa/multi_agent/policy_reviewer_agent.py)）
    - **大白话职责**：独立临床与医保法规“盲审法官”。
    - **核心方法**：`review()`、`build_blind_review_messages()`。
    - **连线去向**：`──[盲审裁决推理]──> LLMProvider`（内部还绑定了法规库 RAG 工具并收集 `[CITE:<id>]` 引文台账）。

---

### 区域 4：安全门禁、工具执行与对账渲染（图第 4 列）

18. **`QualityGate`**（[gates.py](file:///f:/chain/argus-agent/app/core/context/gates.py)）
    - **大白话职责**：贯穿规划与执行的“三道质检闸门”（Gate 1 意图、Gate 2 SQL 语义、Gate 3 结果匹配）+ 人工审批触发器。
    - **核心方法**：`validate_intent()`、`validate_sql_semantics()`、`validate_result_matching()`、`should_trigger_human_approval()`、`should_trigger_critic()`。
    - **连线去向**：`──[核验原型规则约束]──> ArchetypeRegistry`。

19. **`ArchetypeRegistry`**（[archetype_registry.py](file:///f:/chain/argus-agent/app/core/registry/archetype_registry.py)）
    - **大白话职责**：医保审计“业务原型规则字典”（资金对账、名录盘点、性别冲突、伴随依赖缺失、分解收费等）。
    - **核心方法**：`match_archetypes()`、`get_primary_archetype()`。
    - **核心价值**：把分散在各个文件里的“该用哪张表、必须 `GROUP BY` 还是严禁 `LIMIT`”收口成单一事实源。

20. **`ToolEngine`**（[engine.py](file:///f:/chain/argus-agent/app/core/tool_engine/engine.py)）
    - **大白话职责**：所有物理工具执行的“标准化总闸口”。
    - **核心方法**：`execute()`、`get_definitions()`、`_execute_sql_with_heal_flag()`。
    - **连线去向**：`──[表名地面化]──> SchemaGrounder`、`──[11步安全审计]──> SQLGuardian`、`──[物理执行]──> ClickHouseAdapter`。对外永不抛未捕获异常，统一返回结构化 `ToolResult` 和 SHA-256 指纹。

21. **`SQLGuardian`**（[security.py](file:///f:/chain/argus-agent/app/skills/security/security.py)）
    - **大白话职责**：项目的“最高安全护城河”——11 步神经符号 SQL 物理安检流水线。
    - **核心方法**：`validate_sql()`、`inject_settings()`、`ensure_limit()`、`validate_business_logic()`。
    - **连线去向**：依次调用 `SQLInjectionGuard`、`SchemaGrounder`、`SQLASTSecurityAuditor`、`ClickHouseDialectHealer` 等模块，任一关不过直接抛出 `SecurityViolationError` 拦截。

22. **`SQLInjectionGuard`**（`domains/hsa/skills/sql/sql_injection_guard`，已收敛至 [sql_ast_security_auditor.py](file:///f:/chain/argus-agent/domains/hsa/skills/sql/sql_ast_security_auditor.py)）
    - **大白话职责**：安检第 1 关“安检扫描仪”，洗掉多余换行分号，拦截堆叠查询和 MongoDB `$gte` 等非 SQL 注入载荷。
    - **核心方法**：`clean_and_check_injection()`。

23. **`SchemaGrounder`**（[grounder.py](file:///f:/chain/argus-agent/app/core/tool_engine/grounder.py)）
    - **大白话职责**：安检里的“表名列名纠错翻译官”。
    - **核心方法**：`ground_sql()`、`get_registered_tables_hint()`。
    - **设计目的**：大模型经常写出 `dim_hospital`、“费用明细表”这种不存在的假表名，`SchemaGrounder` 用 `sqlglot` AST 直接把它们改写成真实物理表 `fqz_all_yy_yd`、`fqz_fymx_test`，避免无谓报错重试。

24. **`SQLASTSecurityAuditor`**（[sql_ast_security_auditor.py](file:///f:/chain/argus-agent/domains/hsa/skills/sql/sql_ast_security_auditor.py)）
    - **大白话职责**：安检核心“AST 语法树深层审查官”。
    - **核心方法**：`parse_ast()`、`audit_contradiction()`、`audit_table_whitelist()`、`audit_expected_table()`、`audit_disallowed_nodes()`、`align_table_case()`、`inject_tenant_isolation()`。
    - **连线去向**：`──[拦截恒假互斥条件]──> ContradictionDetector`。不仅放行 CTE 临时别名防误杀，还会强制在 `WHERE` 里注入 `aaa027 = tenant_id` 做到行级租户隔离。

25. **`ContradictionDetector`**（[contradiction_detector.py](file:///f:/chain/argus-agent/app/core/guardrails/contradiction_detector.py)）
    - **大白话职责**：专抓“逻辑自相矛盾条件”的静态扫描器（比如 `WHERE gend = '1' AND gend = '2'`）。
    - **核心方法**：`detect()`。
    - **去掉它的问题**：这种矛盾 SQL 查数据库不会报错，而是静默返回 0 条结果，会让系统误以为“完全合规零违规”，造成严重漏报。

26. **`ClickHouseDialectHealer`**（[clickhouse_healer.py](file:///f:/chain/argus-agent/domains/hsa/protocol/clickhouse_healer.py)）
    - **大白话职责**：方言“外科自愈医生”，把大模型惯用的 MySQL/PG 写法（如 `DATE_FORMAT`、`IFNULL`、年份字面量、别名遮蔽）在 AST 上无感改写成合法的 ClickHouse 语法。
    - **核心方法**：`heal()`、`heal_expression()`。

27. **`AuditReportRenderer`**（[report_renderer.py](file:///f:/chain/argus-agent/domains/hsa/reporting/report_renderer.py)）
    - **大白话职责**：五章节结构化审计报告的“排版印刷机”。
    - **核心方法**：`render()`、`clean_and_parse_raw_data()`、`prepare_conclusion_prompt()`。
    - **连线去向**：`──[确定性对账]──> AuditMetricEvaluator`、`──[语义与证据核验]──> PrecisionBooster`。同时对敏感身份字段脱敏并跑法条引文门禁，防止大模型编造法条编号。

28. **`AuditMetricEvaluator`**（[audit_metric_evaluator.py](file:///f:/chain/argus-agent/domains/hsa/reporting/audit_metric_evaluator.py)）
    - **大白话职责**：铁面无私的“财务核算审计员”（确定性对账核心）。
    - **核心方法**：`extract_totals()`、`evaluate()`。
    - **关键能力**：能识别并剥离 `UNION ALL` 带来的汇总尾行防止重复累加，绝不把商品开具数量当成违规笔数，保证报告总金额和总笔数 100% 忠实于底层明细。

29. **`PrecisionBooster`**（[booster.py](file:///f:/chain/argus-agent/app/core/booster.py)）
    - **大白话职责**：报告出炉前的最后一道“事实一致性质检仪”。
    - **核心方法**：`calculate_hard_metrics()`、`verify_evidence_grounding()`、`verify_semantic_alignment()`。
    - **设计目的**：核对报告里的文字结论有没有和底层 SQL 的查询逻辑跑偏（例如 SQL 查的是零发现，报告却编出违规）。

---

### 区域 5：算力路由、记忆中枢与底层设施（图最右侧第 5 列）

30. **`SessionStore`**（[session_store.py](file:///f:/chain/argus-agent/app/core/memory/session_store.py)）
    - **大白话职责**：多租户、多用户会话历史和标题的“总台账”，底层可在 SQLite 与 PostgreSQL 间切换。
    - **核心方法**：`record_turn()`、`get_session()`、`list_sessions()`、`update_session()`。

31. **`LLMProvider`**（[llm_provider.py](file:///f:/chain/argus-agent/app/core/llm_provider.py)）
    - **大白话职责**：全系统唯一的大模型调用“总插线板”，所有智能体调模型都得插在它上面。
    - **核心方法**：`chat()`、`_enrich_context_if_needed()`、`_finalize_llm_response()`。
    - **连线去向**：
      - `──[GSSC上下文治理]──> ContextBuilder`
      - `──[按角色获取模型]──> ModelManager`
      - `──[上报Token与延迟]──> UsageTracker`
      - `──[读取经验/回写工作记忆]──> MemoryHub`
    - **核心价值**：内置消息链协议修复和最多 3 次自动换绑端点重试。

32. **`ContextBuilder`**（[context_builder.py](file:///f:/chain/argus-agent/app/core/context/context_builder.py)）
    - **大白话职责**：Token 预算有限时的“信息打包员”（Gather → Select → Structure → Compress）。
    - **核心方法**：`build_optimal_context()`。
    - **设计目的**：防止把全库表结构和几十轮历史对话一股脑塞给大模型撑爆上下文窗口，优先保住当前规则、便签和相关性最高的历史。

33. **`ModelManager`**（[model_manager.py](file:///f:/chain/argus-agent/app/infra/model_manager.py)）
    - **大白话职责**：统筹本地服务探测、模型注册表与算力池调度的“算力总管”。
    - **核心方法**：`get_llm_by_role()`、`get_adaptive_llm()`、`probe_all_endpoints()`、`get_model_list()`。
    - **连线去向**：`──[委托算力池路由]──> ModelPoolRouter`。

34. **`ModelPoolRouter`**（[model_pool_router.py](file:///f:/chain/argus-agent/app/infra/model_pool_router.py)）
    - **大白话职责**：算力池里的“智能负载均衡器与故障切换器”。
    - **核心方法**：`get_llm_from_pool()`、`get_adaptive_llm()`、`get_llm_by_role()`。
    - **连线去向**：`──[选优端点建降级链]──> EndpointPoolManager`、`──[校验限流与稳定性]──> UsageTracker`。会自动用 LangChain `with_fallbacks` 把备选模型串成降级链，跳过正在冷却的节点。

35. **`EndpointPoolManager`**（[endpoint_pool_manager.py](file:///f:/chain/argus-agent/app/infra/endpoint_pool_manager.py)）
    - **大白话职责**：记录每个大模型 API 接入点配置、权重和实时冷却状态的“点名册”。
    - **核心方法**：`select_best_endpoint()`、`record_failure()`、`record_success()`。
    - **核心算法**：按 `权重 × 稳定性分 × 剩余配额系数` 打分挑出当前最优端点，某个池子全挂时自动切到 `fallback_pool`。

36. **`UsageTracker`**（[usage_tracker.py](file:///f:/chain/argus-agent/app/infra/usage_tracker.py)）
    - **大白话职责**：算力“电表与熔断器”，盯住每分钟 RPM/TPM 滑动窗口并在连续报错时拉黑坏节点。
    - **核心方法**：`record_usage()`、`check_limit()`、`get_stability_score()`。

37. **`MemoryHub`**（[manager.py](file:///f:/chain/argus-agent/app/core/memory/manager.py)）
    - **大白话职责**：全系统的“四层大脑记忆中枢”（Working / Semantic / Episodic / Perceptual），支持按租户物理分片。
    - **核心方法**：`query()`、`recall()`、`add_memory()`、`consolidate()`、`forget_memories()`。
    - **核心能力**：入库前先过 PII 敏感信息脱敏，检索时做两阶段重排，后台每小时自动执行三维记忆淘汰 GC。

38. **`Neo4jManager`**（[neo4j_manager.py](file:///f:/chain/argus-agent/app/infra/neo4j_manager.py)）
    - **大白话职责**：Neo4j 图数据库“连接管家”，负责执行 Cypher 欺诈团伙查询和返回图谱本体结构。
    - **核心方法**：`execute_cypher()`、`get_ontology()`、`get_audit_graph_hints()`。
    - **自愈特性**：自动把易踩坑的 `neo4j://` 协议修成 `bolt://`，先用 2 秒端口探活防长时间卡死。

39. **`ClickHouseAdapter`**（[adapters.py](file:///f:/chain/argus-agent/app/core/tool_engine/adapters.py)）
    - **大白话职责**：实现 `IDbExecutionAdapter` 抽象接口的真实 ClickHouse 数仓“插头”。
    - **核心方法**：`query()`。
    - **测试设计**：正是因为有了这层适配器抽象，跑 `pytest -m unit` 单元测试时只要注入 `FakeDbAdapter`，不用连真 ClickHouse 就能把全套流水线测通。

---

## 四、看这张图最容易问的 5 个问题

1. **为什么 `AuditCoderAgent` 不自己直接连 ClickHouse，中间非要隔一个 `ToolEngine` 和 `SQLGuardian`？**
   因为大模型写 SQL 会犯四类致命错误：编造不存在的表名/字段、写出 MySQL 方言、漏写租户隔离条件、甚至写出自相矛盾的恒假 `WHERE`。把 `ToolEngine -> SchemaGrounder -> SQLGuardian -> ClickHouseAdapter` 抽成固定管道，任何业务节点都不可能绕过这 11 道安检去碰生产库。

2. **为什么图里 `SQLAuditorSubagent` 的箭头又连回了 `AuditCoderAgent`？**
   这不是死循环，而是**复用 + 隔离**：L2 并发核查的每一个子维度，本质上依然要写 SQL 并经过同样的安全门禁。`SQLAuditorSubagent` 为每个子维度新建一份干净隔离的状态字典，再去调用 `AuditCoderAgent.execute()`，既享受到 L1 的全套安全防护，又不会让多个并发维度把消息历史搅在一起。

3. **为什么几乎每个智能体类（`AuditPlannerAgent`、`AuditCoderAgent`、`AuditReflectionAgent`、`GraphDetectiveSubagent`、`PolicyReviewerSubagent`）都连向 `LLMProvider`？**
   如果每个智能体自己创建 `ChatOpenAI` 客户端，一旦遇到限流、超时、Token 统计漏记或提示词预算失控，每个文件都要改一遍。统一收口到 `LLMProvider`，智能体只需要说“我要用 `planner` 或 `auditor` 角色思考”，底下的上下文裁剪、协议修复、3 次换绑重试和计费全自动完成。

4. **为什么 `AuditReportRenderer` 一定要连 `AuditMetricEvaluator`，不能让大模型读完数据自己总结“共违规 12 笔、金额 3.5 万”？**
   这是医保审计系统的底线原则（**确定性对账铁律**）：大模型很容易在跨行心算、或遇到 `UNION ALL` 汇总行时把总数算翻倍，一旦报告里的涉案金额和底层明细对不上就是严重事故。所以笔数和金额 100% 由 `AuditMetricEvaluator` 用 Python 硬算，大模型只写定性总结。

5. **为什么 `PolicyReviewerSubagent` 要做“盲审”，不让它看前面生成的 SQL？**
   防止“确认偏见”（自己说服自己）。如果把前面怎么拼 SQL 的推理过程也喂给复核员，大模型往往会顺着前文的思路说“有道理”。隐去 SQL 只给客观结果样本和法条基准，它才敢客观指出“这批记录里包含肿瘤化疗合理用药，应当打回剔除”。
