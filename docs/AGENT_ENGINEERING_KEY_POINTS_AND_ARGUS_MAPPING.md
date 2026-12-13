# Agent 工程实战关键点与 Argus-Agent 落地全景图

> 本文档将 Agent 工程化落地的核心知识体系（记忆治理、路由与防跑偏、LangGraph 状态机与续跑、多智能体协同、自愈与硬护栏、RAG 检索与隔离、多维评测与数据飞轮）逐项映射到 **Argus-Agent** 的真实源码与取舍边界，供系统学习与面试复盘使用。

---

## 一、记忆系统：分层、准入防投毒与冲突消解

### 1. 记忆分层与存储四分支
- **短期记忆（Working Memory）**：驻留当前上下文或高速缓存（L0 进程内存 + L1 Redis，TTL 3600s），随会话清理，避免污染长期知识。
  - 源码：[working.py](../app/core/memory/types/working.py)、[turn_history_compactor.py](../app/core/context/turn_history_compactor.py)、[rolling_summary.py](../app/core/memory/rolling_summary.py)
- **长期记忆四分支**：
  - **Vector（语义向量）**：FAISS / Milvus 检索相似审计经验（[semantic_memory.py](../app/core/memory/semantic_memory.py)）
  - **Graph（实体关系）**：Neo4j 医疗机构与图谱关联（`GraphStorage`）
  - **KV（缓存索引）**：Redis L1 热点缓存与 `ActionCache`（[action_cache.py](../app/core/memory/action_cache.py)）
  - **Event Stream（情景时序）**：`EpisodicMemory`（`episodic.db`）与 Checkpointer 时间轴

### 2. 长期记忆准入门禁（5 类垃圾 + 注入拦截）
- **绝对禁区**：临时任务状态（STRICT BLOCK，仅允许留存 `working` 记忆）、代码模式与路径、Git 历史、调试堆栈细节、配置明文、Prompt 注入指令（`PROMPT_INJECTION`）。
- **落地实现**：
  - 通用记忆准入：[admission_guard.py](../app/core/memory/admission_guard.py)（接入 [manager.py](../app/core/memory/manager.py) `add_memory()` 与 `consolidate()`）
  - SQL 经验防投毒：[consolidation_guard.py](../app/core/memory/consolidation_guard.py)（拦截 `fqz_temp_*` 临时表、DDL/DML 与逻辑矛盾）
  - 临时便签生命周期收敛：[memory_tools.py](../domains/hsa/skills/federated/memory_tools.py)（`todo`/`blocker` 强制 `ttl_days <= 1`）

### 3. 相对日期绝对化、Scope 隔离与冲突消解
- **相对日期归一化**：入库前幂等补注绝对日期（如 `上个月(2026-11)`），防止跨月召回失真 → [date_normalizer.py](../app/core/memory/date_normalizer.py)
- **多租户与用户 Scope 隔离**：写入区分 `scope="user"` / `"tenant"`，召回端通过 `MemoryHub._filter_by_scope()` 过滤他人的个人偏好 → [manager.py](../app/core/memory/manager.py)
- **时间戳 + 特例/极性联合消解 + 时间衰减精排**：同 `(entity, attribute)` 冲突由 `MemoryConflictArbiter` 基于时间戳、特例覆盖通则与正反极性裁决，胜出者软覆写旧记录（`is_superseded=True` 保留溯源）；召回精排阶段由 `HybridReranker` 计算时间衰减权重（`exp(-0.05 * days)`） → [conflict_arbiter.py](../app/core/memory/conflict_arbiter.py)、[hybrid_reranker.py](../app/core/memory/hybrid_reranker.py)

---

## 二、工作模式与路由：规则先行、克制拆分子智能体

### 1. ReAct + Plan-Execute + Workflow 三合一
- **Workflow（外层硬化主干）**：`ALIGNER → PLANNER / MULTI_AGENT_HUB → SQLEXEC ⇄ CRITIC → CONSOLIDATOR → REPORTER` 确定性主链 → [agent_graph.py](../domains/hsa/orchestration/agent_graph.py)
- **Plan-Execute（中层拆解）**：`PlannerAgent` 与 `DynamicSupervisor` 先规划子任务契约再分发 → [planner_agent.py](../domains/hsa/agents/planner_agent.py)、[dynamic_supervisor.py](../domains/hsa/multi_agent/dynamic_supervisor.py)
- **ReAct（内层循环）**：`SQLEXEC` 内按报错/结果边推理边调工具（受步数与震荡检测保护）

### 2. 混合路由与否定句防误伤
- **规则串联 + 模型兜底**：`TierClassifier`（L0/L2 规则）`>` `fast_router` `>` `plan_execution_hybrid`（语义模型按需兜底），常态请求 0 Token 直通。
- **否定词窗口守卫**：检查关键词前 8 字符是否含否定/排除词（如“不用看图谱”“不考虑豁免”），避免误触 `L2_MULTI_AGENT` → [tier_classifier.py](../domains/hsa/multi_agent/tier_classifier.py)

---

## 三、多智能体协同（拆、分、通、协）与 SSoT 防级联污染

- **拆与分**：`L2_MULTI_AGENT` 明确拆分为 `SQLAuditorAgent`、`GraphDetectiveAgent`、`PolicyReviewerAgent`，各自拥有独立 Prompt 与 `*_prompt_assembler.py` 上下文边界 → [hub_orchestrator.py](../domains/hsa/multi_agent/hub_orchestrator.py)
- **通（SSoT 字段级写权限锁）**：通过 `NODE_WRITE_ALLOWLIST` 与 `guard_state_patch()` 约束 8 大图节点的写权限（如 `REPORTER` 严禁覆写 `sql_query` / `raw_data`），防止静默级联污染 → [state_governance.py](../app/core/state_governance.py)、[agent_graph.py](../domains/hsa/orchestration/agent_graph.py)
- **防状态膨胀**：RAG 正文外置存储而非全量塞进 State → [citation_store.py](../app/core/rag/citation_store.py)；SQL 返回行截断 → [sql_result_sanitizer.py](../domains/hsa/skills/sql/sql_result_sanitizer.py)

---

## 四、LangGraph 断点续跑、Time Travel 与 HITL

- **生产级持久化（防重启清零与多机路由漂移）**：支持 SQLite（单机）与 Postgres（多 Pod 集群）后端，内置 `assert_state_serializable()` 预检 → [checkpointer.py](../app/core/checkpointer.py)
- **恢复前环境校验**：断点恢复前检查 `temp_table` 是否仍存活，失效则自动清空防报错 → [hsa_stream_coordinator.py](../domains/hsa/api/hsa_stream_coordinator.py)
- **Time Travel（历史分叉与人工干预）**：支持按任意历史 `checkpoint_id` 克隆分叉推演与线索覆写 → [graph_state_orchestrator.py](../domains/hsa/orchestration/graph_state_orchestrator.py)
- **HITL 人工接管**：法律域支持缺证据中断与恢复（[legal_stream_coordinator.py](../domains/legal/api/legal_stream_coordinator.py)）；医保域只读查询遇死胡同通过 `ReflectionDiagnosticPolicy` 进入受限核查报告。

---

## 五、执行护栏、显性/隐性失败自愈与早停熔断

- **神经符号与出站边界**：
  - `ToolEngine` Pydantic 入参本地强校验 → [engine.py](../app/core/tool_engine/engine.py)
  - `sqlglot` AST 静态拦截一切非只读 DDL/DML（[sql_ast_security_auditor.py](../domains/hsa/skills/sql/sql_ast_security_auditor.py)）
  - 独立安全策略层（[probe_guard.py](../app/skills/security/probe_guard.py)）与出口单一通道 `EgressGate`（[app/api/egress/policy.py](../app/api/egress/policy.py)）
- **显性失败自愈与 0 行宽化重查**：
  - L1 确定性热修复（[clickhouse_error_healer.py](../domains/hsa/protocol/clickhouse_error_healer.py)）+ L2 反思纠偏（`ReflectionAgent`）
  - `*_name = 'xxx'` 返回 0 行时自动宽化为 `LIKE '%xxx%'` 重查 → [sql_execution_pipeline.py](../domains/hsa/skills/sql/sql_execution_pipeline.py)
- **隐性失败早停与全局预算熔断**：
  - **动作指纹死循环/震荡检测**：检测 `A → A → A` 与 `A ↔ B` 交替震荡 → [loop_detector.py](../app/core/tool_engine/loop_detector.py)
  - **通用底座运行期预算熔断**：统一在底座按配置卡死单轮 Token/成本/步数上限 → [run_budget_guard.py](../app/core/guardrails/run_budget_guard.py)、[chat_stream_coordinator.py](../app/api/chat_stream_coordinator.py)

---

## 六、RAG 链路、权限隔离与大表格处理

- **混合检索与重排**：Markdown 语义切分（[markdown_chunker.py](../app/core/memory/markdown_chunker.py)）+ 稠密/稀疏双路向量 + RRF 重排（[rag_fusion_ranker.py](../app/core/rag/rag_fusion_ranker.py)）+ 可点击引用溯源（`CitationLedger`）
- **物理级权限隔离（绝不靠 Prompt）**：SQL 强注 `tenant_id` 隔离条件、记忆目录物理分片、服务端 `ARGUS_ADMIN_TOKEN` 鉴权
- **大表格抽帧与确定性核算**：Schema 裁剪只给表头目录、`DocumentStore` 分页/取表工具（[document_store.py](../app/core/documents/document_store.py)）、`row_totals_extractor.py` 确定性核算全量汇总

---

## 七、多维评测体系与半自动数据飞轮

- **三层量化指标**（[models.py](../app/core/evaluation/models.py)、[scorers.py](../app/core/evaluation/scorers.py)）：
  - **结果**：`task_completion_rate`、`amount_match`、`count_match`
  - **过程/漂移**：`tool_first_pass_rate`、`tool_final_success_rate`、`tool_heal_rate`（SRR）、`avg_turns_per_case`、`avg_plan_revisions`、`rollback_rate`、`e2e_p50/p95_ms`、`cost_usd`
  - **质量与安全**：`hallucination_rate`、`rules or refusal` 套件与 `egress` 守卫
- **半自动 Badcase 飞轮**（[badcase_collector.py](../app/core/evaluation/badcase_collector.py)）：
  - 自动采集 4 类高价值信号入 `data/badcases.jsonl`：`REPEATED_QUESTION`（对话入口）、`USER_THUMBS_DOWN`（`/agent/feedback`）、`ESCAPE_HATCH_TRIGGERED`（逃生舱）、`ZERO_ROW_ENTITY_MISS`（0 行漏查），离线评审后沉淀进 `run_ci_eval.py` 金标准回归集。

---

## 八、工程取舍边界（明确不做的项）

1. **Kafka + CDC 实时灌水**：医保法规属低频更新文档，离线索引脚本 + 后台异步入库已足够。
2. **线上 5% 灰度 & 影子双流**：当前靠离线 CI 门禁与 `fork_session` 分叉回放即可，待大规模多版本线上并行时再加。
3. **运行时“错题本”召回**：避免把错误 SQL 塞回上下文诱导模型抄错；失败样本统一走 `badcases.jsonl` 离线修规则。
4. **副作用 `Action Key` 幂等锁**：因 ClickHouse 强制只读，暂无发邮件/转账/改业务库类外部副作用；若未来接入写工单工具再加。

---

## 九、配套验证命令

```bash
pytest tests/unit/egress tests/unit/test_badcase_collector.py tests/unit/test_action_loop_detector.py tests/unit/test_memory_admission_guard.py tests/unit/test_memory_date_normalizer.py tests/unit/test_memory_scope_recall.py tests/unit/test_conflict_arbiter_confidence.py tests/unit/test_hsa_tier_classifier_negation.py tests/unit/test_zero_row_relax_and_repeat.py tests/unit/test_hsa_resume_env_check.py tests/unit/test_hsa_time_travel_fork.py tests/unit/test_state_write_guard.py tests/unit/test_run_budget_and_drift_metrics.py -o "addopts=" -q
```
