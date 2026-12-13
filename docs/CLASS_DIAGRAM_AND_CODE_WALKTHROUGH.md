# Argus-Agent 全景类关系图与源码架构导读

> **项目定位**：面向医保基金智能监督检查的 **FastAPI + LangGraph** 多智能体审计系统。核心设计哲学遵循 **Neuro-Symbolic Guardrails（神经符号双层防线）** 与 **Matt Pocock Deep Modules（深模块：窄接口 + 深实现）**，将大模型的语义推理能力限制在“方法论规划、SQL 生成、结论摘要”三个窄窗口内，把 **AST 安全校验、方言纠偏、金额笔数对账、多轮记忆与算力路由** 全部收敛至确定性 Python 代码中。

---

## 一、全链路「类到类」核心连线总图

以下只画**类到类（Class → Class）**的真实调用连线，一眼看清请求是如何从入口一路穿透到底层数据库与大模型算力池的（交互式高亮版本见 [argus_class_connection_graph.html](file:///C:/Users/Aren/.gemini/antigravity/brain/083e223c-b480-4f61-b667-79e00d405d55/argus_class_connection_graph.html)）：

```mermaid
flowchart LR
    %% 1. 接入与流式层
    Replay["StreamReplayBuffer"] -->|断线订阅续传| Stream["ChatStreamCoordinator"]
    Stream -->|翻译SSE帧| Translator["_LangGraphEventTranslator"]
    Stream -->|异常熔断| Breaker["StreamCircuitBreaker"]
    Stream -->|持久化会话| Sess["SessionStore"]
    Stream -->|驱动主图| Graph["AgentGraph"]

    %% 2. 主图与前置对齐
    Graph -->|读写三层状态| State["AuditState"]
    Graph -->|指代消解| Rewriter["ContextualQueryRewriter"]
    Graph -->|语义漏斗| Funnel["SemanticFunnel"]
    Graph -->|L1/L2定级| Sup["DynamicSupervisor"]

    %% 3. L1 单专家主轨
    Graph -->|PLANNER| Planner["AuditPlannerAgent"]
    Graph -->|SQLEXEC| Coder["AuditCoderAgent"]
    Graph -->|CRITIC| Critic["AuditReflectionAgent"]
    Graph -->|CONSOLIDATOR| Consol["AuditConsolidatorAgent"]
    Graph -->|REPORTER| Renderer["AuditReportRenderer"]

    %% 4. L2 异构多专家轨
    Graph -->|MULTI_AGENT_HUB| Hub["MultiAgentHubOrchestrator"]
    Hub -->|1.图谱侦查| GraphDet["GraphDetectiveSubagent"]
    Hub -->|2.并发数仓| SQLPool["SQLAuditorSubagent"]
    Hub -->|3.盲审复核| Reviewer["PolicyReviewerSubagent"]
    GraphDet -->|执行Cypher| Neo4j["Neo4jManager"]
    SQLPool -->|隔离调用| Coder
    SQLPool -->|核算笔数金额| Metric["AuditMetricEvaluator"]

    %% 5. 门禁与工具安全执行
    Planner -->|Gate1意图校验| Gate["QualityGate"]
    Coder -->|Gate2/3校验| Gate
    Gate -->|核验原型规则| Arch["ArchetypeRegistry"]
    Coder -->|执行工具| Engine["ToolEngine"]
    Engine -->|表名地面化| Grounder["SchemaGrounder"]
    Engine -->|11步安检| Guard["SQLGuardian"]
    Engine -->|物理查数| CH["ClickHouseAdapter"]
    Guard -->|防注入| Inj["SQLInjectionGuard"]
    Guard -->|AST白名单与隔离| AST["SQLASTSecurityAuditor"]
    Guard -->|方言自愈| Healer["ClickHouseDialectHealer"]
    AST -->|拦截恒假条件| Contra["ContradictionDetector"]

    %% 6. 对账渲染、算力与记忆
    Renderer -->|确定性对账| Metric
    Renderer -->|语义核验| Booster["PrecisionBooster"]
    Planner -->|推理| LLM["LLMProvider"]
    Coder -->|推理| LLM
    Critic -->|诊断| LLM
    GraphDet -->|生成Cypher| LLM
    Reviewer -->|盲审推理| LLM
    Consol -->|沉淀经验| Mem["MemoryHub"]
    LLM -->|GSSC上下文| Ctx["ContextBuilder"]
    LLM -->|写工作记忆| Mem
    LLM -->|上报计费| Usage["UsageTracker"]
    LLM -->|取模型| Mgr["ModelManager"]
    Mgr -->|算力路由| Router["ModelPoolRouter"]
    Router -->|选优端点| Pool["EndpointPoolManager"]
    Router -->|校验限流| Usage
```

---

## 二、图 1：编排层、三层状态契约与 DI 容器类关系图

主图的状态 `AuditState` 采用 **三层 TypedDict 组合**，将框架通用控制字段、任务中间产物、医保领域上下文解耦；所有全局单例通过 `ServiceProvider` + `LazyProxy` 实现 **按需延迟实例化与测试隔离覆写**。

```mermaid
classDiagram
    class WorkflowState {
        +Sequence messages
        +str session_id
        +int retry_count
        +int plan_retry_count
        +int sql_retry_count
        +int tool_step_count
        +str error_log
        +bool is_awaiting_human
        +str next_step
    }

    class TaskArtifacts {
        +list tasks
        +str sql_query
        +list sql_history
        +str raw_data
        +int evidence_row_count
        +bool sql_validated
        +list execution_trace
        +dict metadata
        +list retrieved_citations
    }

    class AuditDomainContext {
        +list audit_findings
        +AuditReport structured_report
        +AuditFeedback audit_feedback
        +str methodology
        +str business_scope
        +str temp_table
        +str current_turn_query
        +list accumulated_findings
        +str turn_type
        +list audit_notes
    }

    class AuditState {
    }

    class AuditFinding {
        +str violation_type
        +str evidence
        +float amount
        +int count
        +str policy_basis
    }

    class AuditReport {
        +str summary
        +list findings
        +float total_amount
        +int finding_count
        +str risk_level
        +dict risk_scores
    }

    class AuditFeedback {
        +str decision
        +str reason
        +str corrective_action
    }

    class ExecutionSubState {
        +int retry_count
        +int max_retries
        +list sql_history
        +str internal_critic_log
        +str sql_query
        +str raw_data
        +bool sql_validated
    }

    class AgentGraph {
        +str model_id
        +compile(checkpointer) CompiledStateGraph
    }

    class GraphStateOrchestrator {
        -checkpointer
        +get_timeline_events(session_id) list
        +intervene_findings(session_id, findings) dict
        +fork_session(source_session, target_session) dict
    }

    class PipelineTracker {
        -list _events
        -RLock _lock
        +on_node_start(node, state)
        +on_node_end(node, state, result)
        +on_state_update(node, state, label)
        +get_snapshot(session_id) dict
    }

    class PipelineEvent {
        +str event_type
        +str node
        +str session_id
        +int elapsed_ms
        +str sql_query
        +int retry_count
    }

    class StructuredTracer {
        +span(event_id, node) _SpanContext
        +add_event(event)
        +format_for_prompt(last_n) str
        +to_legacy_list() list
        +to_dict() dict
    }

    class TraceEvent {
        +str event_id
        +str node
        +str status
        +int elapsed_ms
        +int total_tokens()
    }

    class ServiceProvider {
        +dict _factories$
        +dict _instances$
        +dict _overrides$
        +register(name, factory)$
        +resolve(name)$ Any
        +override(name, mock_instance)$
        +dispose_all()$
    }

    class LazyProxy {
        -str _name
        -callable _fallback_factory
        +__getattr__(name) Any
        +__call__(*args, **kwargs) Any
    }

    WorkflowState <|-- AuditState : 继承组合
    TaskArtifacts <|-- AuditState : 继承组合
    AuditDomainContext <|-- AuditState : 继承组合
    AuditDomainContext *-- AuditFinding
    AuditDomainContext *-- AuditReport
    AuditDomainContext *-- AuditFeedback
    AuditReport *-- AuditFinding
    AgentGraph ..> AuditState : 状态驱动
    AgentGraph ..> ExecutionSubState : 子图隔离投影
    GraphStateOrchestrator ..> AgentGraph : 读取与分叉状态
    PipelineTracker *-- PipelineEvent
    StructuredTracer *-- TraceEvent
    LazyProxy --> ServiceProvider : 穿透解析与Override
```

---

## 三、图 2：L1 单专家流水线 & L2 异构多专家协同类关系图

系统根据前置 `ALIGNER` 节点识别的任务复杂度，将请求分流至两条轨道：
- **L1 单专家轨**：`AuditPlannerAgent` → `AuditCoderAgent` ↔ `AuditReflectionAgent` → `AuditConsolidatorAgent`。
- **L2 异构多专家轨**：`DynamicSupervisor`（边界受控的 CoT-First 混合调度器）产出 `OrchestrationPlan`，由 `MultiAgentHubOrchestrator` 串联 **图谱侦查（GraphDetective）→ 并发数仓核算（SQLAuditor 池）→ 盲审法规复核（PolicyReviewer）**，支持打回重算闭环与 Saga 降级补偿。

```mermaid
classDiagram
    class AuditPlannerAgent {
        +plan(state, config) dict
    }

    class AuditCoderAgent {
        -int _max_retries
        +max_retries() int
        +execute(state, config) dict
        -_handle_max_retries(state, tracer, retry) dict
        -_resolve_coder_tools(state) list
        -_invoke_tools_parallel(tool_calls, tools, state) list
        -_process_tool_results(results, state) dict
    }

    class AuditReflectionAgent {
        +int max_retries
        +ReflectionDiagnosticPolicy policy
        +ReflectionPromptAssembler assembler
        +reflect(state, config) dict
    }

    class ReflectionDiagnosticPolicy {
        +int max_retries
        +is_escape_hatch_triggered(retry) bool
        +generate_escape_hatch_message() AIMessage
    }

    class ReflectionPromptAssembler {
        +assemble_critic_messages(state) list
    }

    class AuditConsolidatorAgent {
        +consolidate(state) dict
        +persist_payload(payload) dict
    }

    class ConsolidationPayload {
        +str user_input
        +list tasks
        +str sql
        +list sql_history
        +str methodology
        +bool is_successful
    }

    class ExecutionTier {
        <<enumeration>>
        L0_FAST
        L1_SOLO_SQL
        L2_MULTI_AGENT
    }

    class OrchestrationPlan {
        +ExecutionTier tier
        +bool requires_graph
        +bool requires_policy_review
        +list subtasks
        +str reason
        +str planner_source
        +int max_review_rounds
    }

    class SubTaskSpec {
        +str subtask_id
        +str focus_title
        +str query_instruction
    }

    class DynamicSupervisor {
        -callable _llm_caller
        -int _max_repair_retries
        -StructuredOutputGuard _guard
        +plan(query, rule_plan, config) OrchestrationPlan
    }

    class MultiAgentHubOrchestrator {
        -GraphDetectiveSubagent _graph
        -SQLAuditorSubagent _sql
        -PolicyReviewerSubagent _policy
        +execute_hub(state, config) dict
        -_run_graph_guarded(scope, user_q, config, trace) GraphClueArtifact
        -_run_review_and_revision_loop(...) tuple
    }

    class GraphDetectiveSubagent {
        -list _tools
        +build_isolated_messages(user_query) list
        +investigate(user_query, config) GraphClueArtifact
    }

    class SQLAuditorSubagent {
        -callable _coder_executor
        +run_subtask(subtask, session_id, ...) SQLAuditArtifact
        +run_parallel(subtasks, session_id, ...) list
    }

    class PolicyReviewerSubagent {
        +build_blind_review_messages(...) list
        +review(user_query, sql_artifacts, ...) ReviewVerdictArtifact
    }

    class GraphClueArtifact {
        +bool succeeded
        +bool degraded_to_relational
        +str temp_table
        +int entity_count
    }

    class SQLAuditArtifact {
        +str subtask_id
        +str focus_title
        +str sql_query
        +int row_count
        +float total_amount
        +bool validated
    }

    class ReviewVerdictArtifact {
        +str exemption_notes
        +list statutory_citations
        +str risk_level
        +str verdict
        +RevisionDirective revision_directive
    }

    class RevisionDirective {
        +list target_subtask_ids
        +str exclusion_criteria
        +str reason
    }

    AuditReflectionAgent *-- ReflectionDiagnosticPolicy
    AuditReflectionAgent *-- ReflectionPromptAssembler
    AuditConsolidatorAgent ..> ConsolidationPayload : 提取切片
    OrchestrationPlan *-- ExecutionTier
    OrchestrationPlan *-- SubTaskSpec
    DynamicSupervisor ..> OrchestrationPlan : 生成调度契约
    MultiAgentHubOrchestrator *-- GraphDetectiveSubagent
    MultiAgentHubOrchestrator *-- SQLAuditorSubagent
    MultiAgentHubOrchestrator *-- PolicyReviewerSubagent
    GraphDetectiveSubagent ..> GraphClueArtifact : 产出
    SQLAuditorSubagent ..> SQLAuditArtifact : 产出
    SQLAuditorSubagent ..> AuditCoderAgent : 隔离状态调用
    PolicyReviewerSubagent ..> ReviewVerdictArtifact : 产出
    ReviewVerdictArtifact *-- RevisionDirective
```

---

## 四、图 3：神经符号安全门禁、工具执行与上下文对齐类关系图

这是整个项目的**核心安全护城河**：任何 SQL 在物理入库执行或经验库沉淀之前，必须依次穿透 `SchemaGrounder`（逻辑表名地面化）→ `SQLGuardian`（11 步 AST 安全审计 + 幻觉字段校验 + 租户隔离注入）→ `ClickHouseDialectHealer`（方言错误自愈）；同时由 `QualityGate` 和 `ArchetypeRegistry` 完成意图与业务原型强约束。

```mermaid
classDiagram
    class ToolEngine {
        +IDbExecutionAdapter db_adapter
        -dict _registry
        +get_definitions(dialect, role) list
        +execute(tool_call, context) ToolResult
        -_execute_sql_with_heal_flag(...) tuple
        -_validate_grounded_sql(...) tuple
        -_build_sql_success_result(...) ToolResult
    }

    class IDbExecutionAdapter {
        <<interface>>
        +query(sql)* list
    }

    class ClickHouseAdapter {
        +query(sql) list
    }

    class FakeDbAdapter {
        +dict mock_tables
        +list query_history
        +query(sql) list
    }

    class OpenAIToolAdapter {
        +to_function_def(tool_name, desc, pydantic_cls)$ dict
    }

    class MCPToolAdapter {
        +to_mcp_tool(tool_name, desc, pydantic_cls)$ dict
        +parse_mcp_call(request_payload)$ ToolCallRequest
    }

    class CompensationScope {
        +str session_id
        +list degraded_steps
        +list compensation_records
        +register_compensation(name, fn)
        +record_degradation(tool_name, reason, disclosure)
        +execute_guarded(spec, fn, ...) Any
        +rollback(only_always) list
    }

    class IdempotencyLedger {
        +get(tenant_id, user_id, key) Any
        +record(tenant_id, user_id, key, value)
        +clear()
    }

    class SQLGuardian {
        +validate_sql(sql, tenant_id, expected_table)$ str
        +inject_settings(sql)$ str
        +ensure_limit(sql, default_limit)$ str
        +check_result_reasonableness(sql, results, tasks)$ bool
        +validate_business_logic(rows)$ bool
    }

    class SQLInjectionGuard {
        +clean_and_check_injection(sql)$ str
    }

    class SchemaGrounder {
        +get_table_aliases()$ dict
        +get_column_aliases()$ dict
        +ground_sql(raw_sql)$ tuple
        +get_registered_tables_hint()$ str
    }

    class SQLASTSecurityAuditor {
        +parse_ast(clean_sql)$ Expression
        +audit_contradiction(clean_sql)$
        +audit_table_whitelist(expression)$
        +audit_expected_table(expression, expected_table)$
        +audit_disallowed_nodes(expression)$
        +align_table_case(expression)$
        +inject_tenant_isolation(expression, tenant_id)$ Expression
    }

    class ContradictionDetector {
        +detect(sql)$ ContradictionViolation
    }

    class ClickHouseDialectHealer {
        +heal(sql)$ str
        +heal_expression(expression)$ Expression
    }

    class SecurityViolationError {
    }

    class SQLComplexityError {
    }

    class QualityGate {
        +validate_intent(state)$ dict
        +validate_sql_semantics(state, sql)$ dict
        +validate_result_matching(state)$ dict
        +should_trigger_human_approval(state)$ bool
        +should_trigger_critic(state)$ bool
    }

    class ArchetypeRegistry {
        +match_archetypes(query) list
        +get_primary_archetype(query) AuditArchetype
    }

    class AuditArchetype {
        +ArchetypeCategory category
        +str name
        +tuple target_tables
        +bool requires_group_by
        +bool forbid_raw_limit
        +match_score(query) int
    }

    class FastAuditRouter {
        +classify(query) RouteResult
        +get_all_rules() list
    }

    class SemanticFunnel {
        +FunnelMedicalAligner medical_aligner
        +FunnelIntentRewriter intent_rewriter
        +execute_alignment_flow(query, config) dict
    }

    class ContextualQueryRewriter {
        +resolve_coreference(query, state) TurnAnalysis
        +needs_llm_coreference_fallback(...) bool
        +llm_fallback_rewrite(...) str
    }

    class ContextBuilder {
        +AdaptiveSelector selector
        +ContextBudgetScheduler budget_scheduler
        +build_optimal_context(user_query, history, metadata) list
    }

    IDbExecutionAdapter <|.. ClickHouseAdapter
    IDbExecutionAdapter <|.. FakeDbAdapter
    ToolEngine o-- IDbExecutionAdapter
    ToolEngine ..> OpenAIToolAdapter
    ToolEngine ..> MCPToolAdapter
    ToolEngine ..> SchemaGrounder
    ToolEngine ..> SQLGuardian
    CompensationScope *-- IdempotencyLedger
    SecurityViolationError <|-- SQLComplexityError
    SQLGuardian ..> SQLInjectionGuard
    SQLGuardian ..> SchemaGrounder
    SQLGuardian ..> SQLASTSecurityAuditor
    SQLGuardian ..> ClickHouseDialectHealer
    SQLGuardian ..> SecurityViolationError : 拦截抛出
    SQLASTSecurityAuditor ..> ContradictionDetector
    ArchetypeRegistry *-- AuditArchetype
    QualityGate ..> ArchetypeRegistry : 校验原型一致性
```

---

## 五、图 4：流式接入层与确定性对账渲染层类关系图

- **流式接入层**：`ChatStreamCoordinator` 借助 `_LangGraphEventTranslator` 将 LangGraph v2 事件流转换为强类型 `OutboundItem`，统一经 `app/api/egress/` 的 `EgressGate` 策略门禁渲染为 SSE（或兼容旧前端的 `[[[...]]]` 协议），按来源与受众隔离内部思维链与物理表名，并支持 `StreamReplayBuffer` 断线重连 (`Last-Event-ID`)。
- **对账渲染层**：`AuditMetricEvaluator` 与 `row_totals_extractor` 负责从原始行中确定性核算出 `hard_count` 与 `hard_sum`（含剥离 `UNION ALL` 汇总尾行），`AuditReportRenderer` 确定性拼接 5 章节报告，仅将约 200 字结论摘要委托给大模型并做引文门禁校验。

```mermaid
classDiagram
    class ChatStreamCoordinator {
        +coordinate_stream(request, body, bg_tasks) AsyncGenerator
    }

    class _LangGraphEventTranslator {
        -str _session_id
        -bool _include_tool_io
        +translate(event, state) Iterator
        -_handle_chat_model_stream(...) Iterator
        -_handle_tool_event(...) Iterator
        -_handle_chain_end(...) Iterator
    }

    class _StreamRenderState {
        +str ai_response_content
        +str active_node
        +list internal_thoughts
        +str root_run_id
        +str answer_raw_buffer
        +bool answer_delivered
        +float first_token_ms
        +int total_tokens
    }

    class EgressGate {
        +emit(item) list
        +flush() list
    }

    class StreamReplayBuffer {
        -dict _sessions
        +start_stream(session_id, domain, ...) StreamSessionHandle
        +get_handle(stream_id, ...) StreamSessionHandle
        +subscribe(stream_id, last_event_id) AsyncGenerator
        +prune_expired() int
    }

    class StreamSessionHandle {
        +str stream_id
        +str session_id
        +bool done
        +deque frames
    }

    class SSEEvent {
        +SSEEventType event
        +data
        +str id
        +to_sse_packet() str
        +to_legacy_packet() str
    }

    class StreamCircuitBreaker {
        +classify_and_render(exc)$ str
    }

    class AuditMetricEvaluator {
        +extract_totals(db_rows, sql)$ tuple
        +evaluate(eval_type, gt_count, gt_sum, db_rows, report_text)$ MetricResult
    }

    class MetricResult {
        +int gt_count
        +float gt_sum
        +int det_count
        +float recall_pct
        +float precision_pct
        +float f1_score
    }

    class AuditReportRenderer {
        +clean_and_parse_raw_data(raw_data) list
        +prepare_conclusion_prompt(...) str
        +render(...) RenderedReport
    }

    class RenderedReport {
        +str markdown
        +str summary
        +str risk_level
        +float total_amount
        +int finding_count
        +str sanitized_conclusion
    }

    class ReportSynthesizer {
        +synthesize_workpaper(state)$ str
    }

    class PrecisionBooster {
        +calculate_hard_metrics(raw_data_str)$ tuple
        +verify_evidence_grounding(findings, rows)$ tuple
        +verify_semantic_alignment(sql, report_text)$ tuple
    }

    class AuditVisualizationRegistry {
        +register(topic)
        +render(query, rows) str
    }

    ChatStreamCoordinator ..> _LangGraphEventTranslator : 驱动事件翻译
    ChatStreamCoordinator ..> _StreamRenderState : 维护帧状态
    ChatStreamCoordinator ..> StreamCircuitBreaker : 异常熔断降级
    _StreamRenderState *-- ProtocolInterceptor
    _LangGraphEventTranslator ..> SSEEvent : 生成协议帧
    StreamReplayBuffer *-- StreamSessionHandle
    AuditMetricEvaluator ..> MetricResult : 产出度量
    AuditReportRenderer ..> RenderedReport : 产出报告
```

---

## 六、图 5：分层记忆中枢与基础设施算力路由类关系图

- **分层记忆中枢 (`MemoryHub`)**：模仿人类认知架构拆分为 **工作记忆 (Working)**、**语义记忆 (Semantic)**、**情景记忆 (Episodic)**、**感知记忆 (Perceptual)** 四层；底层通过 `BaseStorage` 协议在本地模式（SQLite + FAISS）与企业模式（PostgreSQL + Milvus/Qdrant）之间无缝切换，并辅以 `HybridReranker`、`MemoryConflictArbiter`、`MemoryEvictionEngine` 和 `PIIScrubber`。
- **算力与图谱基建**：`LLMProvider` 经 `ModelManager` 委托 `ModelPoolRouter` 从 `EndpointPoolManager` 中按权重、稳定性评分和配额系数选优端点，并构造 LangChain `with_fallbacks` 降级链；`UsageTracker` 结合 `UsageWindowTracker` 与 `ModelHealthGovernor` 负责滑动窗口限流与故障熔断拉黑。

```mermaid
classDiagram
    class MemoryHub {
        +SemanticMemory semantic
        +EpisodicMemory episodic
        +PerceptualMemory perceptual
        +WorkingMemory working
        +MemoryEvictionEngine eviction_engine
        +MemoryHealthInspector health_inspector
        +query(text, limit) list
        +recall(query, limit, tenant_id) list
        +add_memory(content, memory_type, ...) str
        +consolidate(key, importance_threshold)
        +forget_memories(strategy, threshold, max_age_days) dict
    }

    class BaseStorage {
        <<interface>>
        +add(items)*
        +search(query, limit)* list
        +get_stats()* StorageStats
    }

    class VectorStorage {
        +upsert_with_conflict_resolution(item, arbiter)
    }

    class RelationalStorage {
        +delete_low_importance(threshold)
        +delete_expired(max_age_days)
    }

    class GraphStorage {
        +get_hints(query) list
    }

    class DistributedVectorStorage {
    }

    class DistributedRelationalStorage {
    }

    class SessionStore {
        -SessionBackend _backend
        -SessionTitleGenerator _title_generator
        +record_turn(...)
        +get_session(session_id) dict
        +list_sessions(...) list
    }

    class _BaseSQLSessionBackend {
        <<abstract>>
        +init_schema()*
        +fetch_session(...)
        +upsert_turn(...)
    }

    class SQLiteSessionBackend {
    }

    class PostgresSessionBackend {
    }

    class LLMProvider {
        +str default_model
        +chat(role, messages, config, state, tools) AIMessage
        -_enrich_context_if_needed(role, messages, state) list
        -_finalize_llm_response(...) Any
    }

    class ModelManager {
        +dict providers
        -LLMFactory _factory
        -EndpointProber _prober
        -ModelPoolRouter _router
        +get_adaptive_llm(model_id, require_tools) tuple
        +get_llm_by_role(role, retry_count, config) tuple
        +probe_all_endpoints()
    }

    class ModelPoolRouter {
        +get_llm_from_pool(pool_id) tuple
        +get_adaptive_llm(model_id, require_tools) tuple
        +get_llm_by_role(role, retry_count, config) tuple
    }

    class EndpointPoolManager {
        +dict pools
        +dict roles
        +dict states
        +select_best_endpoint(pool_id) EndpointConfig
        +record_failure(ep_id, error)
        +record_success(ep_id)
    }

    class UsageTracker {
        -UsageWindowTracker _window_tracker
        -ModelHealthGovernor _governor
        +record_usage(model_id, in_t, out_t, ...)
        +check_limit(model_id) tuple
        +get_stability_score(model_id) float
    }

    class Neo4jManager {
        +execute_cypher(cypher, params)
        +get_ontology() str
        +get_audit_graph_hints() str
    }

    class FieldKnowledgeGraph {
        +resolve(field_name) str
        +sanitize_sql(sql) tuple
    }

    BaseStorage <|.. VectorStorage
    BaseStorage <|.. RelationalStorage
    BaseStorage <|.. GraphStorage
    BaseStorage <|.. DistributedVectorStorage
    BaseStorage <|.. DistributedRelationalStorage
    MemoryHub ..> BaseStorage : 按租户与模式路由
    _BaseSQLSessionBackend <|-- SQLiteSessionBackend
    _BaseSQLSessionBackend <|-- PostgresSessionBackend
    SessionStore o-- _BaseSQLSessionBackend
    LLMProvider --> ModelManager : 获取角色绑定模型
    LLMProvider --> MemoryHub : 注入经验并回写工作记忆
    ModelManager *-- ModelPoolRouter
    ModelPoolRouter --> EndpointPoolManager : 选优端点
    ModelPoolRouter --> UsageTracker : 限流与稳定性校验
```

---

## 七、端到端请求流转图 & L2 多专家协同质证时序图

### 7.1 LangGraph 主图状态机流转图 (`domains/hsa/orchestration/agent_graph.py`)

```mermaid
flowchart TD
    Entry(["用户输入 /api/chat"]) --> ALIGNER["ALIGNER (指代消解 + 语义漏斗 + 分层定级)"]

    ALIGNER -- "synthesis_done (闲聊/底稿直通)" --> REPORTER
    ALIGNER -- "execution_tier == L2_MULTI_AGENT" --> HUB["MULTI_AGENT_HUB (L2 协同中枢)"]
    ALIGNER -- "常规 L0/L1 任务" --> PLANNER["PLANNER (缓存检查 -> 快路 -> LLM 规划)"]

    HUB --> CONSOLIDATOR["CONSOLIDATOR (经验防投毒校验 + 记忆沉淀)"]

    PLANNER -- "Gate 1 意图失败且未超限" --> CRITIC["CRITIC (AuditReflectionAgent 自愈诊断)"]
    PLANNER -- "Gate 1 熔断超限或直通" --> CONSOLIDATOR
    PLANNER -- "规划通过" --> SQLEXEC["SQLEXEC (AuditCoderAgent / ExecutionSubgraph)"]

    SQLEXEC -- "继续工具调用且未达上限" --> SQLEXEC
    SQLEXEC -- "Gate 2/3 或执行异常 (未超限)" --> CRITIC
    SQLEXEC -- "高风险操作触发 HITL" --> HITL["HUMAN_APPROVAL (提交 TaskPool 挂起)"]
    SQLEXEC -- "物理取证锁定 / 快路直通" --> CONSOLIDATOR

    CRITIC -- "诊断为意图/方法论错误" --> PLANNER
    CRITIC -- "诊断为 SQL/执行错误" --> SQLEXEC
    CRITIC -- "重试超 MAX_RETRIES=1 熔断" --> CONSOLIDATOR

    CONSOLIDATOR --> REPORTER["REPORTER (确定性对账 + 五章节渲染 + 引文门禁)"]
    REPORTER --> END_NODE(["END 输出最终报告"])
    HITL --> END_NODE
```

### 7.2 L2 异构多专家协同与打回重算时序图 (`domains/hsa/multi_agent/hub_orchestrator.py`)

```mermaid
sequenceDiagram
    participant Aligner as ALIGNER / DynamicSupervisor
    participant Hub as MultiAgentHubOrchestrator
    participant Scope as CompensationScope
    participant Graph as GraphDetectiveSubagent
    participant SQL as SQLAuditorSubagent Pool
    participant Policy as PolicyReviewerSubagent

    Aligner->>Hub: 传入 OrchestrationPlan (L2_MULTI_AGENT)
    Hub->>Scope: enter async with CompensationScope
    opt plan.requires_graph == true
        Hub->>Scope: execute_guarded(graph_detective)
        Scope->>Graph: investigate(user_q) [隔离关系表 Schema]
        Graph-->>Scope: GraphClueArtifact (temp_table 或降级标志)
    end
    Hub->>SQL: run_parallel(subtasks, graph_clue)
    Note over SQL: 每个子任务独享隔离状态栈, 并发执行 Coder + MetricEvaluator
    SQL-->>Hub: List[SQLAuditArtifact]
    opt plan.requires_policy_review == true
        Hub->>Policy: review(user_q, sql_artifacts) [盲审隐去前序 SQL 推导]
        Policy-->>Hub: ReviewVerdictArtifact (PASS / REVISE)
        loop verdict == REVISE 且未超 max_review_rounds
            Hub->>SQL: run_parallel(目标子任务 + exclusion_criteria)
            SQL-->>Hub: 重算后的 SQLAuditArtifact
            Hub->>Policy: 二次复核终审
        end
    end
    Hub->>Scope: exit (自动 LIFO 回收临时表并保留降级披露)
    Hub-->>Aligner: 合并多维明细 + 汇总方法论 + 引文台账
```

---

## 八、10 分钟源码阅读路线指南

如果你刚接手这个代码库，建议严格按以下 **6 站路线** 顺序阅读，不要从 `app/core/` 的工具细节看起：

| 阅读阶段 | 核心文件 | 重点关注的类 / 函数 | 你将搞懂什么 |
| :--- | :--- | :--- | :--- |
| **第 1 站：系统启动与接入口** | [main.py](file:///f:/chain/argus-agent/app/main.py)<br>[bootstrap.py](file:///f:/chain/argus-agent/app/core/bootstrap.py)<br>[container.py](file:///f:/chain/argus-agent/app/core/container.py)<br>[chat_stream_coordinator.py](file:///f:/chain/argus-agent/app/api/chat_stream_coordinator.py) | `lifespan()`<br>`register_services()`<br>`ServiceProvider` / `LazyProxy`<br>`ChatStreamCoordinator` | 服务是如何延迟注入的；一次 HTTP 请求是如何变成 SSE 事件流并对前端屏蔽内部思考链的 |
| **第 2 站：LangGraph 主图与状态机** | [state.py](file:///f:/chain/argus-agent/app/core/state.py)<br>[case_state.py](file:///f:/chain/argus-agent/domains/hsa/state/case_state.py)<br>[agent_graph.py](file:///f:/chain/argus-agent/domains/hsa/orchestration/agent_graph.py)<br>[graph_route_coordinator.py](file:///f:/chain/argus-agent/domains/hsa/orchestration/graph_route_coordinator.py)<br>[execution_subgraph.py](file:///f:/chain/argus-agent/domains/hsa/orchestration/subgraphs/execution_subgraph.py) | `AuditState` (三层继承)<br>`_build_workflow_skeleton()`<br>`route_sqlexec_post()`<br>`execution_engine_node()` | 主图 8 个节点怎么连接；`MAX_RETRIES=1` 与 `MAX_TOOL_STEPS=5` 如何防止无限死循环 |
| **第 3 站：前置对齐与 L1 智能体** | [aligner_node_orchestrator.py](file:///f:/chain/argus-agent/domains/hsa/agents/aligner_node_orchestrator.py)<br>[planner_agent.py](file:///f:/chain/argus-agent/domains/hsa/agents/planner_agent.py)<br>[coder_agent.py](file:///f:/chain/argus-agent/domains/hsa/agents/coder_agent.py)<br>[reflection_agent.py](file:///f:/chain/argus-agent/domains/hsa/agents/reflection_agent.py)<br>[consolidator_agent.py](file:///f:/chain/argus-agent/domains/hsa/agents/consolidator_agent.py) | `orchestrate_aligner_node()`<br>`AuditPlannerAgent.plan()`<br>`AuditCoderAgent.execute()`<br>`AuditReflectionAgent.reflect()`<br>`AuditConsolidatorAgent.persist_payload()` | 指代消解和语义漏斗如何把口语变成 ICD-10 与临时表；Coder 如何绑定工具、执行、过 Gate 门禁并保全前序取证 |
| **第 4 站：L2 异构多专家协同** | [tier_classifier.py](file:///f:/chain/argus-agent/domains/hsa/multi_agent/tier_classifier.py)<br>[dynamic_supervisor.py](file:///f:/chain/argus-agent/domains/hsa/multi_agent/dynamic_supervisor.py)<br>[hub_orchestrator.py](file:///f:/chain/argus-agent/domains/hsa/multi_agent/hub_orchestrator.py)<br>[graph_detective_agent.py](file:///f:/chain/argus-agent/domains/hsa/multi_agent/graph_detective_agent.py)<br>[sql_auditor_agent.py](file:///f:/chain/argus-agent/domains/hsa/multi_agent/sql_auditor_agent.py)<br>[policy_reviewer_agent.py](file:///f:/chain/argus-agent/domains/hsa/multi_agent/policy_reviewer_agent.py) | `classify_execution_plan()`<br>`DynamicSupervisor.plan()`<br>`MultiAgentHubOrchestrator.execute_hub()` | 复杂飞检/团伙欺诈如何升级为 L2；图谱如何侧载临时表；PolicyReviewer 为何“盲审”且能打回重算 |
| **第 5 站：神经符号防线与工具执行** | [engine.py](file:///f:/chain/argus-agent/app/core/tool_engine/engine.py)<br>[security.py](file:///f:/chain/argus-agent/app/skills/security/security.py)<br>[sql_ast_security_auditor.py](file:///f:/chain/argus-agent/domains/hsa/skills/sql/sql_ast_security_auditor.py)<br>[gates.py](file:///f:/chain/argus-agent/app/core/context/gates.py) | `ToolEngine.execute()`<br>`SQLGuardian.validate_sql()`<br>`SQLASTSecurityAuditor`<br>`QualityGate` | 模型写的 SQL 如何经过地面化重写、11 步 AST 静态安检、租户隔离注入和 ClickHouse 方言自愈 |
| **第 6 站：确定性对账、记忆与算力** | [reporter_node_orchestrator.py](file:///f:/chain/argus-agent/domains/hsa/reporting/reporter_node_orchestrator.py)<br>[audit_metric_evaluator.py](file:///f:/chain/argus-agent/domains/hsa/reporting/audit_metric_evaluator.py)<br>[report_synthesizer.py](file:///f:/chain/argus-agent/domains/hsa/reporting/report_synthesizer.py)<br>[manager.py](file:///f:/chain/argus-agent/app/core/memory/manager.py)<br>[llm_provider.py](file:///f:/chain/argus-agent/app/core/llm_provider.py)<br>[model_pool_router.py](file:///f:/chain/argus-agent/app/infra/model_pool_router.py) | `AuditMetricEvaluator.extract_totals()`<br>`ReportSynthesizer.synthesize_workpaper()`<br>`MemoryHub.recall()`<br>`LLMProvider.chat()`<br>`ModelPoolRouter.get_llm_by_role()` | 为什么报告里的违规笔数和金额绝对不靠 LLM 算；多级记忆如何脱敏与淘汰；模型池如何自动降级切换 |
