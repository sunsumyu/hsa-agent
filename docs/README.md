# Argus-Agent 全域文档总索引与阅读地图 (Documentation Hub)

> 本页是 **Argus-Agent**（医保基金智能稽核与民商事法律多领域认知引擎）的**唯一文档总入口**。
> 全仓文档按 **8 大类别** 统一归口索引；历史演进与早期重复方案已聚合归档至 [docs/archive/README.md](archive/README.md)。

---

## 一、按目标选择阅读路线（4 条黄金路径）

### 路径 A：新手入门 / 源码走读（我想一步步看懂代码怎么跑）
1. **立规矩**：[AGENTS.md](../AGENTS.md)（仓库宪法与六大死门禁） $\to$ [CONTEXT.md](../CONTEXT.md)（14 条核心领域词汇表）
2. **走全流**：[**END_TO_END_DATA_FLOW_WALKTHROUGH.md**](END_TO_END_DATA_FLOW_WALKTHROUGH.md)（真实数据逐帧追踪 + 8 大组件源码级解析 + 本地可观测命令）
3. **看类图**：[CLASS_DIAGRAM_AND_CODE_WALKTHROUGH.md](CLASS_DIAGRAM_AND_CODE_WALKTHROUGH.md) $\to$ [CLASS_CONNECTION_EXPLAINED.md](CLASS_CONNECTION_EXPLAINED.md)（全景类关系图与逐线白话精讲）
4. **查库表**：[domains/hsa/configs/schema_registry.yaml](../domains/hsa/configs/schema_registry.yaml)（物理表、场景映射与标准枚举唯一事实源）

### 路径 B：面试突击（体系化全书 + 高频真题 + 架构辨析）
1. **系统全书 + 30 道核心追问**：[**ARGUS_PROJECT_DESIGN_ARCHITECTURE_AND_INTERVIEW_HANDBOOK.md**](ARGUS_PROJECT_DESIGN_ARCHITECTURE_AND_INTERVIEW_HANDBOOK.md)
2. **近期实战面经深度复盘**：[**RECENT_INTERVIEW_QA_DEEP_DIVE.md**](RECENT_INTERVIEW_QA_DEEP_DIVE.md)（三层意图偏移与前置归一化、向量库选型、Rerank 降级、SDD/TDD、手写引擎、推理协议 400 坑）
3. **架构范式辨析**：[SINGLE_VS_MULTI_AGENT_ARCHITECTURE_ANALYSIS.md](SINGLE_VS_MULTI_AGENT_ARCHITECTURE_ANALYSIS.md)（单 Agent vs 工作流 vs 真多 Agent）
4. **Agent 工程实战关键点全景**：[**AGENT_ENGINEERING_KEY_POINTS_AND_ARGUS_MAPPING.md**](AGENT_ENGINEERING_KEY_POINTS_AND_ARGUS_MAPPING.md)（记忆治理、混合路由、SSoT 隔离、Time Travel、自愈熔断、RAG 与评测飞轮全映射）
5. **专题与交互工具**：[INTERVIEW_GUIDE_LANGSMITH_AND_LANGGRAPH_SUBGRAPHS.md](INTERVIEW_GUIDE_LANGSMITH_AND_LANGGRAPH_SUBGRAPHS.md) & [html/interview_guide.md](../html/interview_guide.md)

### 路径 C：研发与架构演进（改 Prompt、加路由、修门禁、写测试）
1. **防腐与门禁细则**：[guardrails_and_antipatterns.md](guardrails_and_antipatterns.md)（主客体 SQL、AST 拦截、§2.13 出口门禁 `EgressGate`）& [app/api/egress/policy.py](../app/api/egress/policy.py)
2. **工程方法论**：[neuro_symbolic_guardrails_and_agent_engineering_guide.md](neuro_symbolic_guardrails_and_agent_engineering_guide.md) & [ARCHITECTURE_REFACTORING_GUIDE.md](ARCHITECTURE_REFACTORING_GUIDE.md)
3. **多轮状态机与上下文治理（SPEC-227）**：[SPEC_MULTITURN_STATE_MACHINE_AND_CONTEXT_GOVERNANCE.md](SPEC_MULTITURN_STATE_MACHINE_AND_CONTEXT_GOVERNANCE.md)
4. **本地排障与运行指南**：[argus-dev-tools SKILL](../.agents/skills/argus-dev-tools/SKILL.md) & [argus-runbook SKILL](../.agents/skills/argus-runbook/SKILL.md)
5. **AI-Native 研发与跨部门复制手册**：[ai_native_playbook.md](ai_native_playbook.md)（人机边界、并行防过载、`CODEOWNERS` 与效能度量）

### 路径 D：民商事法律智能体专题（`domains/legal`）
- [**domains/legal/README.md**](../domains/legal/README.md)（8 大案由、神经符号门禁、司法精算、OCR/质证、`.docx` 文书导出、SHA-256 审计链与 HTTP API 清单）

---

## 二、高频问题 1 秒速查字典

| 你想了解的具体问题 | 直达文档与章节 |
| :--- | :--- |
| 为什么弃用纯 ReAct，改用“SOP 确定性工作流 + 局部动态路由”？ | [面试全书 Q1](ARGUS_PROJECT_DESIGN_ARCHITECTURE_AND_INTERVIEW_HANDBOOK.md#q1-架构权衡为何弃用纯-react-改用sop-确定性工作流--局部动态路由) / [单 Agent vs 多 Agent 辨析](SINGLE_VS_MULTI_AGENT_ARCHITECTURE_ANALYSIS.md) |
| 一次提问从进入系统到生成报告，每一步 `AuditState` 数据长什么样？ | [端到端演练指南 第 3 章](END_TO_END_DATA_FLOW_WALKTHROUGH.md#3-逐帧数据流转拆解主干视角) |
| 类与类之间如何协作、调用链路如何串起来？ | [CLASS_DIAGRAM_AND_CODE_WALKTHROUGH.md](CLASS_DIAGRAM_AND_CODE_WALKTHROUGH.md) / [CLASS_CONNECTION_EXPLAINED.md](CLASS_CONNECTION_EXPLAINED.md) |
| 记忆检索（3 倍粗排 + 4 因子精排）与 RAG（BM25 + RRF + Rerank 降级）怎么实现？ | [端到端演练指南 4.4 ~ 4.5](END_TO_END_DATA_FLOW_WALKTHROUGH.md) / [近期面经 Q3 & Q4](RECENT_INTERVIEW_QA_DEEP_DIVE.md) |
| 出口单一通道 `EgressGate` 如何隔离普通用户与管理员的思维链/遥测/中间态？ | [AGENTS.md §一.6](../AGENTS.md) / [guardrails_and_antipatterns.md §2.13](guardrails_and_antipatterns.md#213-出口门禁-egress-gate--single-outbound-boundary) |
| 什么是“主客体颠倒”、“单行伪排除”、“恒假互斥谓词”、“剥离 `UNION ALL` 确定性对账”？ | [CONTEXT.md](../CONTEXT.md) / [guardrails_and_antipatterns.md](guardrails_and_antipatterns.md) |
| 6 个消息清洗/压缩模块干什么？豆包 Thinking 为何丢 `reasoning_content` 报 400？ | [端到端演练指南 4.7](END_TO_END_DATA_FLOW_WALKTHROUGH.md) / [近期面经 Q7](RECENT_INTERVIEW_QA_DEEP_DIVE.md) |
| 模型 JSON 截断怎么防？`json-repair`、受控解码状态机（开源 vs 闭源）与四层降级怎么配合？ | [针对性面经 Q7](TARGETED_INTERVIEW_QA_FOR_JD_MATCHING.md#q7-模型-json-截断工具调用失败或生成错误-sql-怎么办) |
| Python Agent 与 Java 微服务怎么跨栈通信（HTTP+SSE vs RPC）？`@tool` 怎么反向调 Java？ | [针对性面经 Q12](TARGETED_INTERVIEW_QA_FOR_JD_MATCHING.md#q12-python-ai-agent-如何无缝集成到企业现有的-java-微服务架构中) |
| 怎么用 `AGENTS.md` + `CONTEXT.md` + SDD/TDD + GitHub Actions CI 管住 AI 团队协作？ | [针对性面经 Q2 & Q3](TARGETED_INTERVIEW_QA_FOR_JD_MATCHING.md#q2-为什么写-agentsmd怎么划定ai-能自己干什么什么必须人审的边界) |
| 本地怎么启动服务、怎么探测 ClickHouse / Neo4j / 模型池、怎么跑零成本单测？ | [argus-runbook](../.agents/skills/argus-runbook/SKILL.md) / [argus-dev-tools](../.agents/skills/argus-dev-tools/SKILL.md) / [scripts/README.md](../scripts/README.md) |

---

## 三、全仓文档分类总表

### 1. 项目宪法、领域词汇与工程护栏（权威 SSOT）

| 文档 | 定位 | 核心内容摘要 |
| :--- | :---: | :--- |
| [AGENTS.md](../AGENTS.md) | `唯一宪法` | 六大死门禁（AST 拦截、确定性对账、基线诚信、目录边界、Windows 启动、出口单一通道）与验证命令 |
| [CONTEXT.md](../CONTEXT.md) | `领域 SSOT` | 14 条医保审计与出口门禁统一核心词汇表及避坑用语 |
| [README.md](../README.md) | `项目概览` | 项目顶层介绍、真实目录结构、快速启动与门禁命令总览 |
| [guardrails_and_antipatterns.md](guardrails_and_antipatterns.md) | `防腐细则` | 主客体 SQL 语法约束、12 条神经符号反模式、§2.13 出口门禁规约 |
| [app/api/egress/policy.py](../app/api/egress/policy.py) | `策略表` | SSE 事件、带内标签、交付节点、API 路由与受众放行的唯一策略代码 |
| [argus-dev-tools SKILL](../.agents/skills/argus-dev-tools/SKILL.md) | `运维技能` | 统一使用 `tools/dev_toolkit.py` 探测 DB / Model / Graph / Log 的规范 |
| [argus-runbook SKILL](../.agents/skills/argus-runbook/SKILL.md) | `启动手册` | Windows 本地启动后端/前端/ClickHouse 与端口/代理排障指南 |

### 2. 架构导读、端到端演练与类图解析

| 文档 | 核心内容摘要 |
| :--- | :--- |
| [END_TO_END_DATA_FLOW_WALKTHROUGH.md](END_TO_END_DATA_FLOW_WALKTHROUGH.md) | 真实样本端到端数据流演练 + 8 大组件源码级 Deep Dive + 消息清洗压缩对比 + 本地可观测命令 |
| [CLASS_DIAGRAM_AND_CODE_WALKTHROUGH.md](CLASS_DIAGRAM_AND_CODE_WALKTHROUGH.md) | 全景类关系图与核心源码架构导读 |
| [CLASS_CONNECTION_EXPLAINED.md](CLASS_CONNECTION_EXPLAINED.md) | 「类到类连线图」逐线白话精讲 |
| [SINGLE_VS_MULTI_AGENT_ARCHITECTURE_ANALYSIS.md](SINGLE_VS_MULTI_AGENT_ARCHITECTURE_ANALYSIS.md) | 深度辨析 Agentic Workflow vs 真多 Agent、单 Agent 收敛边界（确定性三明治）及 L0/L1/L2 演进 |

### 3. 多领域扩展专题（Legal Domain）

| 文档 | 核心内容摘要 |
| :--- | :--- |
| [domains/legal/README.md](../domains/legal/README.md) | 民商事法律智能体深模块：8 大案由、神经符号门禁、司法精算、OCR/质证、`.docx` 导出、防篡改审计链与 API 清单 |

### 4. 面试技术全书与实战复盘

| 文档 | 核心内容摘要 |
| :--- | :--- |
| [ARGUS_PROJECT_DESIGN_ARCHITECTURE_AND_INTERVIEW_HANDBOOK.md](ARGUS_PROJECT_DESIGN_ARCHITECTURE_AND_INTERVIEW_HANDBOOK.md) | 全景架构设计、高频核心 30 题标准回答与原理拆解、真实代码反模式、算法与底层机制 |
| [RECENT_INTERVIEW_QA_DEEP_DIVE.md](RECENT_INTERVIEW_QA_DEEP_DIVE.md) | 近期实战面试 8 大高频追问深度复盘（小模型偏移、前置归一化、向量库选型、Rerank、SDD/TDD、手写引擎、协议异构、Planner 双态规划） |
| [INTERVIEW_NOTES_EMBEDDING_MEMORY_AND_PLANNER.md](INTERVIEW_NOTES_EMBEDDING_MEMORY_AND_PLANNER.md) | Embedding 选型实测（384/512/768 维对比）、4 层经验沉淀与防污染加固、`schema_hash` 原子写与 Planner 三级漏斗面试学习笔记 |
| [INTERVIEW_GUIDE_LANGSMITH_AND_LANGGRAPH_SUBGRAPHS.md](INTERVIEW_GUIDE_LANGSMITH_AND_LANGGRAPH_SUBGRAPHS.md) | 可观测数据飞轮与 LangGraph `execution_subgraph` 状态隔离演进实战 |
| [AGENT_ENGINEERING_KEY_POINTS_AND_ARGUS_MAPPING.md](AGENT_ENGINEERING_KEY_POINTS_AND_ARGUS_MAPPING.md) | Agent 工程实战七大关键点与 Argus-Agent 源码/护栏/取舍边界全量对照图 |
| [TARGETED_INTERVIEW_QA_FOR_JD_MATCHING.md](TARGETED_INTERVIEW_QA_FOR_JD_MATCHING.md) | 针对 4 类目标 JD + 2026-12-13 外网真实面经（小红书/牛客/GitHub等）的 20 道高频题、来源日期标签与 ReAct 手撕代码模板 |
| [RAG_MQE_HYDE_DEBUGGING_AND_INTERVIEW_NOTES.md](RAG_MQE_HYDE_DEBUGGING_AND_INTERVIEW_NOTES.md) | RAG 扩写检索（MQE/HyDE/RRF/Rerank）真实排障、双重 HyDE 根治、消融实证与 60 秒面试 STAR 模板 |
| [EMBEDDING_AND_RAG_EVAL_INTERVIEW_NOTES.md](EMBEDDING_AND_RAG_EVAL_INTERVIEW_NOTES.md) | 双项目 Embedding 配置化改造、60,201 条全量法规库重建踩坑复盘、5 组实测数据与高频面试 Q&A |
| [INTERVIEW_CASE_STUDY_LAW_PDF_OCR_AND_DOC_AUDIT.md](INTERVIEW_CASE_STUDY_LAW_PDF_OCR_AND_DOC_AUDIT.md) | 千级法律 PDF OCR 清洗、双栏切偏根治、页眉页脚聚类防误删与全仓文档治理实战复盘（含 5 道高频 Q&A） |
| [html/interview_guide.md](../html/interview_guide.md) | 本地交互式面试准备网页（`html/interview_prep.html`）使用说明 |

### 5. 核心技术规范（SPECs）、重构指南与 ADR

| 文档 | 主题域 | 核心内容摘要 |
| :--- | :---: | :--- |
| [neuro_symbolic_guardrails_and_agent_engineering_guide.md](neuro_symbolic_guardrails_and_agent_engineering_guide.md) | 神经符号门禁 | System 1（概率生成）+ System 2（`sqlglot` AST 与形式化代数校验）深度耦合指南 |
| [AGENT_ENGINEERING_CHECKLIST_2026.md](AGENT_ENGINEERING_CHECKLIST_2026.md) | 架构与可靠性清单 | 基于 8 篇 2026 一线实证文献提炼的 6 大反直觉陷阱表与 20 条二元工程检查清单（含 `0f6e88d` 落地关联） |
| [ARCHITECTURE_REFACTORING_GUIDE.md](ARCHITECTURE_REFACTORING_GUIDE.md) | 架构与深模块 | 深模块原则落地、职责解耦与防腐接缝设计规范 |
| [REFACTORING_SPEC_DEEP_MODULES_AND_HELLO_AGENTS.md](REFACTORING_SPEC_DEEP_MODULES_AND_HELLO_AGENTS.md) | TDD 重构规约 | 深模块与 TDD 架构驱动规约（关联单测 `tests/unit/test_refactoring_deep_modules_and_tdd.py`） |
| [SPEC_MULTITURN_STATE_MACHINE_AND_CONTEXT_GOVERNANCE.md](SPEC_MULTITURN_STATE_MACHINE_AND_CONTEXT_GOVERNANCE.md) | 多轮会话治理 | `SPEC-227`：多轮状态机解耦、原子化指代消解管道与长链上下文脱水规约 |
| [SPEC_COGNITIVE_PIPELINE_SLIMMING_AND_TOKEN_REDUCTION.md](SPEC_COGNITIVE_PIPELINE_SLIMMING_AND_TOKEN_REDUCTION.md) | 成本与延迟优化 | 认知流水线轻量化重构、冗余 LLM 节点剪枝与 Token 预算治理 |
| [SPEC_DETERMINISTIC_CACHE_AND_SCHEMA_SEAMS.md](SPEC_DETERMINISTIC_CACHE_AND_SCHEMA_SEAMS.md) | 缓存与 Schema | `SPEC-221`：确定性 ActionCache 自愈、查询端窄投影与实体 Schema 映射接缝 |
| [SPEC_OBSERVABILITY_DATA_FLYWHEEL_AND_LANGSMITH_DEEP_MODULES.md](SPEC_OBSERVABILITY_DATA_FLYWHEEL_AND_LANGSMITH_DEEP_MODULES.md) | 可观测飞轮 | 可观测追踪深模块与评测回流数据飞轮规范 |
| [agent_blind_benchmark_10scopes_report_and_architecture_adr.md](agent_blind_benchmark_10scopes_report_and_architecture_adr.md) | 盲测复盘与 ADR | 10 大审计盲测维度综合评测报告与深模块架构决策记录 |
| [enterprise_dynamic_threshold_strategy.md](enterprise_dynamic_threshold_strategy.md) | 动态阈值引擎 | 基于机构等级与业务场景的动态分位数（P95/P99）阈值策略（测试说明见 [dynamic_threshold_unit_tests.md](dynamic_threshold_unit_tests.md)） |
| [hsa_sql_performance_and_logic_optimization_plan.md](hsa_sql_performance_and_logic_optimization_plan.md) | ClickHouse 优化 | 医保审计 SQL 逻辑硬化与千万级宽表检索加速方案 |

#### 5.1 SDD 演进规范与实施计划库（`docs/superpowers/` & `.superpowers/sdd/`）

> 执行过程任务简报与进度追踪归档于 `.superpowers/sdd/`；以下为设计与实施计划主档：

| 日期 | 演进专题 | 设计规格书（Spec） | 实施计划（Plan） |
| :---: | :--- | :--- | :--- |
| 2026-11-26 | 零幻觉文档溯源与引用护栏 | [Spec](superpowers/specs/2026-11-26-zero-hallucination-citation-traceability-design.md) | [Plan](superpowers/plans/2026-11-26-zero-hallucination-citation-traceability.md) |
| 2026-11-25 | 全栈异构多智能体架构 | [Spec](superpowers/specs/2026-11-25-heterogeneous-multi-agent-design.md) | [Plan](superpowers/plans/2026-11-25-heterogeneous-multi-agent.md) |
| 2026-11-17 | 通用 Agent 框架解耦与民商事法律智能体 | [Spec](superpowers/specs/2026-11-17-generic-framework-and-legal-agent-design.md) | [Plan](superpowers/plans/2026-11-17-generic-framework-and-legal-agent.md) |
| 2026-11-02 | 企业级可观测性与 Rust 替代设计 | [Rust 替代 Spec](superpowers/specs/2026-11-02-rust-langsmith-alternative-design.md) | [LangSmith 集成 Plan](superpowers/plans/2026-11-02-enterprise-observability-langsmith-integration.md) |
| 2026-11-02 | Qdrant Cloud 向量双引擎接入 | [Spec](superpowers/specs/2026-11-02-qdrant-cloud-integration-design.md) | [Plan](superpowers/plans/2026-11-02-qdrant-cloud-integration.md) |
| 2026-10-14 | 多轮状态机与上下文治理 | [Spec](superpowers/specs/2026-10-14-multiturn-state-machine-and-context-governance.md) | — |
| 2026-10-11 | 系统级架构收敛与评测夹具 | — | [Plan](superpowers/plans/2026-10-11-systemic-architecture-and-benchmark-fixtures.md) |
| 2026-10-07 | 认知防腐护栏与反思闭环（Phase 1 & 2） | [Spec](superpowers/specs/2026-10-07-cognitive-guardrails-and-reflection-spec.md) | [Phase 1](superpowers/plans/2026-10-07-cognitive-guardrails-and-reflection.md) / [Phase 2](superpowers/plans/2026-10-07-cognitive-guardrails-phase2.md) |
| 2026-10-06 | 基础设施解耦（`ResilientChatModel`）与盲测根治 | [Spec](superpowers/specs/2026-10-06-phase1-infrastructure-decoupling-design.md) | [Infra Plan](superpowers/plans/2026-10-06-phase1-infrastructure-decoupling.md) / [Blind Audit Plan](superpowers/plans/2026-10-06-agent-blind-audit-architecture.md) |

### 6. 数据库语义字典、业务百科与法规语料

| 文档 / 配置 | 核心内容摘要 |
| :--- | :--- |
| [domains/hsa/configs/schema_registry.yaml](../domains/hsa/configs/schema_registry.yaml) & [domains/hsa/configs/audit_knowledge_base.json](../domains/hsa/configs/audit_knowledge_base.json) | 运行时权威 Schema 配置与审计规则知识库 |
| [database_data_scopes.md](database_data_scopes.md) & [database_mapping.md](database_mapping.md) | 测试集物理数据范围规范与全域业务语义字典 |
| [medical_audit_encyclopedia.md](medical_audit_encyclopedia.md) & [db_schema_clickhouse.md](db_schema_clickhouse.md) | 32 表业务百科索引与 ClickHouse 详表结构 |
| [1000_business_audit_scenarios.md](1000_business_audit_scenarios.md) & [FRAUD_NETWORK_TEMPLATE.md](FRAUD_NETWORK_TEMPLATE.md) | 医保实战业务场景题库与团伙欺诈扩展模板 |
| [official_hsa_regulations_corpus.md](../data/knowledge_base/regulations/official_hsa_regulations_corpus.md) & [hsa_comprehensive_regulations_corpus.md](../data/knowledge_base/regulations/hsa_comprehensive_regulations_corpus.md) | 国家医保局行政法规语料库（另有早期 [hsa_rules_v1.md](../data/knowledge_base/regulations/hsa_rules_v1.md)） |

### 7. 工程运维、脚本、评测与基准目录指南

| 文档 | 核心内容摘要 |
| :--- | :--- |
| [scripts/README.md](../scripts/README.md) | `scripts/` 目录下标准化运维、造数、语料同步与评测 CLI 清单 |
| [tests/eval/README.md](../tests/eval/README.md) | `basic` / `fuzzy` / `refusal` / `rules` / `user_perspective` 五大评测 Suite 与运行控制指南 |
| [scratch/README.md](../scratch/README.md) | `scratch/` 临时目录规范与受保护基准真值文件说明 |
| [data/audit_notes.md](../data/audit_notes.md) | 运行时审计笔记与核查记录 |
| `artifacts/`（`eval_runs/`、`bfcl_reports/`、`bfcl_results/`、`gaia_reports/`、`gaia_results/`） | 评测运行快照、BFCL/GAIA 基准报告与离线审计产物输出目录 |

### 8. 历史归档与早期演进聚合（仅供溯源）

- [**docs/archive/README.md**](archive/README.md)：**统一归档索引**——已将 2026-05 ~ 06 的早期架构白皮书、记忆演进方案、重复重构迭代（V2/V4/V5/Roadmap）、单点修复方案、早期 Master 手册及历次基准日志统一归档至 `docs/archive/`（含 `architecture_v1_v37/`、`plans_and_analyses_2026q2/`、`master/`、`benchmark_logs/`），并标注现行替代文档。
- [docs/archive/master/README.md](archive/master/README.md)：早期 Master 系列分章手册（`01_system_architecture` ~ `06_audit_scenarios`）。
- [FIXES.md](../FIXES.md)：早期安全审计修复进度台账（V60 / V179.x）。
- [tools/_history_chunk.md](../tools/_history_chunk.md)：V1.0 ~ V90.6 技术演进全志原始切片。
- 早期实跑日志与报告：[docs/archive/benchmark_logs/](archive/benchmark_logs/)、[tests/eval/benchmark_report.md](../tests/eval/benchmark_report.md)、[data/performance_audit_report.md](../data/performance_audit_report.md)、[data/test_qa_new_02_report.md](../data/test_qa_new_02_report.md)。
