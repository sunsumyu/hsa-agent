# 📚 HSA-Agent 核心技术文档索引

> [!NOTE]
> **历史归档版本（2026-05）**：本目录为早期版本分章手册，仅供历史演进溯源参考；当前最新架构、源码导读与全仓文档总入口请查阅 **[docs/README.md](../../README.md)** 与 **[END_TO_END_DATA_FLOW_WALKTHROUGH.md](../../END_TO_END_DATA_FLOW_WALKTHROUGH.md)**。

---

## 文档地图

```
docs/master/
├── README.md                        ← 你在这里（文档索引）
│
├── 01_system_architecture.md        ← 整体架构 & 全链路生命周期
├── 02_semantic_funnel.md            ← 语义漏斗泛化引擎
├── 03_security_and_multitenancy.md  ← SQL 安全防御 & 多租户隔离
├── 04_rag_knowledge_ingestion.md    ← RAG 知识摄取与向量化流程
├── 05_context_engineering.md        ← 企业级上下文工程（GSSC）
└── 06_audit_scenarios.md            ← 业务场景效率对比 & 任务拆解示例
```

---

## 各文档内容概览

### 01 - 系统整体架构与全链路请求生命周期
**阅读对象**：所有开发者、架构评审、新成员入职首读。  
**核心内容**：
- 系统全景 Mermaid 拓扑图（User → Portal → AgentGraph → 分层记忆 → 物理基础设施）
- 核心状态机节点拓扑（Planner → Coder → Critic → Consolidator → Reporter → HITL）
- 统一状态上下文 `AuditState` TypedDict 完整字段定义
- 五大子智能体职责矩阵（物理文件路径 + 核心职责）
- 全链路 7 阶段生命周期详解（以"感冒在小诊所花了大价钱"为完整实例）
- 工业级审计协议（意图强化、方法论白盒化、防御性推理）

---

### 02 - 语义漏斗（Semantic Funnel）泛化架构设计
**阅读对象**：核心算法开发者、评估/测试同学、负责 Recall 提升的攻坚人员。  
**核心内容**：
- 为什么需要语义漏斗？（硬编码穷举地狱的根本问题）
- 四大核心支柱：① Query Rewrite（意图重写与泛化）② Vectorized RAG（ICD-10 相似度对齐与零样本推理兜底）③ Graph Hierarchy（Neo4j 多跳推理与联邦侧载）④ Dynamic Baseline（双阶段 SQL 统计学防漏检）
- LangGraph `semantic_aligner_node` 完整集成代码
- Benchmark 提分效益（Recall 5→9.5 分，Success 6→10 分）

---

### 03 - 安全防御、多租户隔离与数据合规设计
**阅读对象**：安全工程师、合规审计员、多租户部署负责人。  
**核心内容**：
- 四大安全隔离设计原则
- 总体多租户架构 Mermaid 图（协程隔离 → AST 注入 → 记忆分片 → 脱敏）
- 三大核心隔离支柱：① `ContextVar` 协程安全上下文 ② AST 级 SQLGuardian（DML 拦截、字段幻觉纠错、行政区划零信任注入）③ 多级记忆物理分片路由（LOCAL/ENTERPRISE 双模式）
- PII 不可逆脱敏正则引擎（身份证、手机号、银行卡、邮箱、姓名）
- Redis 分布式写互斥锁防脏写

---

### 04 - RAG 知识摄取与向量化处理流程
**阅读对象**：负责政策文件入库、知识库维护的工程师。  
**核心内容**：
- PDF/Office → FAISS 的完整 6 步流程（含 Mermaid 流程图）
- 核心文件矩阵表（`RAGTool` / `SemanticMemory` / `rag_utils` / `VectorStorage` / `LocalEmbeddingEngine`）
- 标题层次感知分割算法（大纲栈扫描原理与代码）
- CJK-Aware Token 估算器（中文×1.5、英文×0.4 物理校准）
- 嵌入预处理降噪（Markdown 格式符号剥离）
- FAISS `IndexFlatIP` + L2 归一化 = 余弦相似度索引原理
- RAG 检索回溯流程（HyDE + MQE 查询扩展）

---

### 05 - 企业级上下文工程与 GSSC 设计标准
**阅读对象**：负责 Token 优化、成本控制、上下文治理的工程师。  
**核心内容**：
- 为什么需要工业级上下文工程？（四大黄金法则）
- GSSC 架构详解：Gather / Select / Structure / Compress 四阶段
- `ContextPacket` 与 `ContextConfig` 数据包规格（含 Token 估算器）
- `ContextBuilder` 生产级 GSSC 核心流水线实现
- AOP 切面式自动注入（`LLMProvider` 自动装填，Agent 业务层零耦合）
- 长时程三驾马车：① Compaction 压缩整合 ② NoteTool 结构化外部笔记（Append-Only 事务追加策略）③ Sub-agent 分治架构
- JIT 渐进式上下文披露引擎
- 学术原型 vs. 生产级架构对比表

---

### 06 - 医保审计业务场景：效率对比与任务拆解示例库
**阅读对象**：产品经理、销售/BD、业务顾问、面试准备。  
**核心内容**：
- **第一部分**：10 大典型场景传统模式 vs. Agent 模式效率对比（场景覆盖：分解住院、超限用药、已故报销、性别冲突、串换项目、跨院同日、高频购药、进销存对账、套餐检查、大额扫描）
- 综合效率对比总结表（平均任务周期、准入门槛、覆盖深度、证据链质量）
- **第二部分**：20 个常用审计命题的 PLANNER 任务拆解标准示例（含具体工具调用、SQL 参数与审计判定逻辑）

---

## 文档维护规范

> [!IMPORTANT]
> 1. **代码变动必须同步更新对应文档**。禁止在未更新架构设计的情况下直接修改核心状态机。
> 2. **文档编号代表阅读顺序**，从 01 到 06 逐层深入，新成员应按顺序阅读。
> 3. **合并原则**：主题高度重叠的内容应合并到同一文件，严禁在不同文件中出现重复的代码块或设计描述。

---
*本索引由 HSA-Agent 架构团队维护 | 最新更新时间：2026-05-19*
