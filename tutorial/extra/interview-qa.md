# 番外 1：高频面试追问与架构权衡速查

本页把 **Argus-Agent** 中最常被追问的 6 个设计问题，按「为什么这么做、代码落在哪、对应哪一章」整理出来。每个回答都标出了主线课程与源码精读的位置，方便回到正文核对。

---

## Q1：为什么不用纯 ReAct，而用「固定流程主干 + 局部条件路由」？

- **问题**：纯粹让模型每一步自由决定下一步，控制流难以预测，延迟和成本不稳定，也不容易写离线测试；写成完全固定的线性流程，又缺少纠错和分流能力。
- **做法**：用 LangGraph 搭建固定流程主干。主图共 6 个主干节点（`ALIGNER`、`PLANNER`、`SQLEXEC`、`CRITIC`、`CONSOLIDATOR`、`REPORTER`）加 2 个分支节点（`MULTI_AGENT_HUB`、`HUMAN_APPROVAL`），条件判断集中在 `graph_route_coordinator.py`。
- **限制循环**：`MAX_RETRIES = min(settings.max_agent_retries, 1)`，最多再尝试 1 次；单次 `SQLEXEC` 阶段最多 5 步工具调用（`MAX_TOOL_STEPS = 5`）。取得有效查询结果后，`route_sqlexec_post` 会直接进入 `CONSOLIDATOR`，不再让模型复述一轮。
- **对应章节**：主线课程[第 4 章](../course/04.md)；源码精读[第 1 章](../chapters/ch01-why-production-agent.md)、[第 2 章](../chapters/ch02-architecture-and-langgraph.md)。

---

## Q2：Text-to-SQL 写出「语法正确但业务错误」的 SQL，怎么拦？

- **规划与 SQL 生成分开**：`PLANNER` 只确定审计主体、违规客体、审计原型和核查步骤，不写 SQL；`SQLEXEC` 再结合 Schema 生成候选。
- **按问题选表，注入完整字段**：`SchemaInjector` 先做场景/领域分类，确定目标表后注入该表的完整字段 DDL 和时间范围（数据来自 `schema_registry.yaml`），避免只召回部分字段导致漏列。
- **执行前用 AST 检查**：`SQLGuardian.validate_sql()` 按 11 步处理候选 SQL，包括注入预检、表名对齐、字段纠错、`sqlglot` AST 解析与恒假矛盾拦截、表前缀白名单与场景表校验、DDL/DML 拦截、ClickHouse 方言修正、字段存在性校验、复杂度审计、表名大小写对齐，以及按 `aaa027` 注入统筹区过滤条件。
- **对应章节**：主线课程[第 6 章](../course/06.md)、[第 7 章](../course/07.md)、[第 8 章](../course/08.md)；源码精读[第 4 章](../chapters/ch04-planner-and-archetypes.md)、[第 5 章](../chapters/ch05-schema-and-text2sql.md)、[第 6 章](../chapters/ch06-neuro-symbolic-ast-gate.md)。

---

## Q3：报告里的笔数、金额和法条引文怎样保证与证据一致？

- **数字由程序重算**：`row_totals_extractor.py` 用 `sqlglot` AST 识别笔数列和金额列，排除表示药品数量的 `cnt`，剥离 `UNION ALL` / `ROLLUP` 拼接的汇总尾行，按底层结果行计算笔数和金额。
- **报告分五章渲染**：`report_renderer.py` 用 Python 拼接第 1、2、3、5 章的数据、表格和风险等级；只有第 4 章核查结论交给模型撰写（约 150~300 字），降低长报告被截断的风险。
- **引文核验**：模型结论里的法条引文要与本轮检索结果及已登记的静态依据核对，匹配不上的引文会被拦截；`CitationStore` 保存引用记录，供复核时定位原文。
- **对应章节**：主线课程[第 10 章](../course/10.md)、[第 14 章](../course/14.md)；源码精读[第 8 章](../chapters/ch08-deterministic-reconciliation.md)。

---

## Q4：怎样避免把错误查询写成经验，并隔离不同用户的数据？

- **写入前先判断任务是否成功**：`CONSOLIDATOR` 遇到未成功的任务直接跳过，不写入经验。
- **按任务类型决定写到哪里**：多 SQL 或多专家任务（`execution_tier == "L2_MULTI_AGENT"` 或 `sql_history` 超过 1 条）跳过单条 `ActionCache` 和单条 SQL 复用校验，只写情景记忆；单 SQL 任务要先通过 `validate_sql_for_consolidation`（拒绝空 SQL、临时表 `fqz_temp_*`、DDL/DML、语法错误和恒假矛盾），再写入经验库和动作缓存，并记录 `schema_hash` 与 `prompt_version` 指纹。表结构变化后，旧缓存因指纹不一致自动失效。
- **读取时做隔离与清理**：`MemoryHub` 先按 `limit * 3` 超量召回，经 `_filter_by_scope` 按用户/租户过滤，再重排；另有默认每 3600 秒运行一次的定期清理（GC）和 PII 脱敏。
- **对应章节**：主线课程[第 12 章](../course/12.md)；源码精读[第 10 章](../chapters/ch10-memory-and-anti-poisoning.md)。

---

## Q5：流式输出时，怎么防止思考草稿、SQL 和内部表名泄露给普通用户？

- **唯一出口 `EgressGate`**：所有发往客户端的内容经 `app/api/egress/policy.py` 的策略表定级。级别按来源（事件类型 + 节点角色）确定；受众由服务端判定（`ARGUS_ADMIN_TOKEN` 或本机直连），未登记的事件、节点和路由默认拒绝。
- **历史记录只认实际交付正文**：落盘只使用 `gate.delivered_answer`（只累计 ANSWER 级别内容）。读取历史时，`history_messages_for_client` 会对 AI 正文再执行一次 `filter_answer_text`（重复过滤结果不变），避免旧数据或历史接口绕过出口检查。
- **把规则写进测试**：`pytest tests/unit/egress -o "addopts="` 会检查新增事件、节点和路由是否已登记。
- **对应章节**：主线课程[第 11 章](../course/11.md)；源码精读[第 9 章](../chapters/ch09-egress-gate.md)。

---

## Q6：混合 RAG（MQE/HyDE + BM25 + RRF + Rerank）有哪些实际处理？

- **多路并发、单路失败跳过**：MQE、HyDE、多路 Dense 与全量 BM25 通过 `asyncio.gather(..., return_exceptions=True)` 并发执行；某一路抛异常时记录 warning 并跳过，其余候选继续融合。返回值只有候选列表，没有结构化的降级标记。
- **减少重复生成**：调用方已经提供 `hyde_doc` 时，`_expand_retrieval_queries` 会直接使用它，不再调用 `generate_hyde_document`；同理，预先生成的 `mqe_queries` 也不会重复生成。
- **低分时再尝试一次**：只有同时满足「关闭 MQE 与 HyDE」「启用远程重排」「`auto_slow_fallback` 为真」「Top-1 的 `rerank_score` 在 `[0, 0.15)` 内」时，才会调用 `_rescue_hits_with_legal_intents` 抽取检索要素并重新召回一次；默认开启 MQE/HyDE 时不会走这条分支。阈值可用 `RERANK_SLOW_FALLBACK_THRESHOLD` 调整。
- **重排失败保留融合顺序**：未配置 `RERANK_API_URL`、请求超时或报错时，`rerank_hits_with_api_or_fallback` 返回 RRF 融合后的顺序。
- **对应章节**：主线课程[第 13 章](../course/13.md)；源码精读[第 11 章](../chapters/ch11-hybrid-rag-and-fallback.md)。

---

## 仓库里的延伸资料

仓库 `docs/` 目录还保存了几份设计与面试资料，可与本教程配合阅读：

- `docs/ARGUS_PROJECT_DESIGN_ARCHITECTURE_AND_INTERVIEW_HANDBOOK.md`（整体架构与 30 道追问）
- `docs/RECENT_INTERVIEW_QA_DEEP_DIVE.md`（8 类高频问题的复盘）
- `docs/SINGLE_VS_MULTI_AGENT_ARCHITECTURE_ANALYSIS.md`（单 Agent、工作流与多 Agent 的区别）
- `docs/TARGETED_INTERVIEW_QA_FOR_JD_MATCHING.md`（按岗位方向整理的 20 道问题与 ReAct 示例）

---

[返回学习路线](../README.md) · [经典场景与自测问题清单](classic-scenarios-and-questions.md)
