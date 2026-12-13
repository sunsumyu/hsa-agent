# Argus-Agent：多智能体医保智能审计与法律推理引擎

**Argus-Agent** 是基于 **FastAPI + LangGraph** 构建的多智能体认知审计系统，聚焦 **医保基金智能稽核（HSA）** 与 **民商事法律推理（`domains/legal`）** 两大垂直领域。系统将大模型的概率语义推理与确定性神经符号门禁（`sqlglot` AST 校验、逻辑矛盾拦截、确定性数据对账、出口单一通道 `EgressGate`）深度结合，确保在海量结算数据与复杂法规场景下实现可解释、低幻觉、合规可控的端到端交付。

> 📚 **全仓文档总索引**：所有架构导读、端到端数据流演练、技术规范（SPEC）、业务百科与面试全书，请统一查阅 **[docs/README.md](docs/README.md)**。

---

## 核心架构与能力

1. **认知解耦与神经符号门禁**：将意图规划（`AuditIntent` 中的 `audit_subject` / `violation_feature` / `AuditArchetype`）与 SQL 语法合成解耦；在物理执行与经验入库前执行 `sqlglot` AST 安全与逻辑矛盾静态拦截（详见 [docs/guardrails_and_antipatterns.md](docs/guardrails_and_antipatterns.md)）。
2. **物理真实对齐与动态 Schema**：通过 `domains/hsa/configs/schema_registry.yaml` 与 `SchemaManager` 实时注入 ClickHouse 物理表结构与枚举契约，消除字段幻觉。
3. **确定性对账与记忆防投毒**：违规笔数与涉案金额由确定性代码直接核算底层结果行（含剥离 `UNION ALL` 汇总尾行）；经验库沉淀前经 AST 静态校验防污染。
4. **出口单一通道（Egress Gate）**：所有发往客户端的内容统一由 `app/api/egress` 的 `EgressGate` 依据 `policy.py` 按受众与内容级别放行渲染，严禁思维链或内部诊断信息外泄。
5. **双域扩展能力（`domains/legal`）**：支持民商事 8 大案由三段论推理、司法精算、扫描件 OCR、跨文书质证、`.docx` 修订稿/诉状导出与 SHA-256 防篡改审计链（详见 [domains/legal/README.md](domains/legal/README.md)）。

---

## 目录结构概览

```text
argus-agent/
├── AGENTS.md           # 仓库唯一权威宪法与死门禁
├── CONTEXT.md          # 领域核心词汇表（14 条统一业务语言）
├── app/                # 领域无关核心应用与通用底座
│   ├── api/            # FastAPI 路由与出口门禁（egress/）
│   ├── core/           # 通用状态与治理、记忆/向量适配、护栏、RAG、评测与工具引擎
│   ├── infra/          # Neo4j、Redis、模型与算力池路由基础设施
│   ├── skills/         # 通用安全技能（security/）
│   ├── data/           # 数据访问与校验逻辑
│   └── static/         # 静态资源
├── cores/              # 多领域插件化抽象底座（base.py、capabilities/、domains/）
├── domains/            # 垂直业务领域实现
│   ├── hsa/            # 医保智能审计领域（agents、orchestration、reporting、skills、state、configs、infra）
│   └── legal/          # 民商事法律智能体深模块
├── configs/            # 全局模型提供商、端点池、角色档位与通用阈值矩阵配置
├── data/               # 法规语料、知识库索引与审计笔记
├── docs/               # 全域文档中心（总索引见 docs/README.md）
├── html/               # 监控看板与交互式面试工具
├── scripts/            # 标准化运维、造数、语料与评测 CLI（见 scripts/README.md）
├── tools/              # 统一只读诊断工具箱（dev_toolkit.py）
└── tests/              # 单元测试（tests/unit/）、集成测试（tests/integration/）与评测套件（tests/eval/）
```

---

## 快速启动与验证

> [!IMPORTANT]
> **Windows 运行时底线**：后端必须通过 `python -m app.main` 启动（内置 `WindowsSelectorEventLoopPolicy` 与 `PHOENIX_GRPC_PORT=4517`），切勿绕过入口直接启动。

1. **安装依赖与配置环境**：
   ```powershell
   pip install -r requirements.txt
   # 配置 .env（ClickHouse、Neo4j、模型 API Key 等）
   ```

2. **启动服务**：
   ```powershell
   python -m app.main
   ```

3. **常用验证命令（切勿裸跑 `pytest`，默认会触发高成本 LLM 评测）**：
   ```powershell
   # 纯单元测试（零 LLM 消耗）
   pytest tests/unit -o "addopts="

   # 出口门禁架构守卫
   pytest tests/unit/egress -o "addopts="

   # 静态代码质量审计
   python scripts/code_quality_audit.py

   # 统一只读诊断工具箱（DB / Model / Graph / Log）
   python tools/dev_toolkit.py --help

   # 本地 CI 门禁评测
   python scripts/run_ci_eval.py --mode local
   ```

---

## 核心文档直达

- **[文档总索引与阅读地图](docs/README.md)** — 按角色与问题 1 秒直达全部文档
- **[AGENTS.md](AGENTS.md)** — 仓库宪法、六大死门禁与标准验收命令
- **[CONTEXT.md](CONTEXT.md)** — 领域核心术语表与反模式关联
- **[端到端数据流实战演练](docs/END_TO_END_DATA_FLOW_WALKTHROUGH.md)** — 真实样本逐帧走查与核心组件源码解析
- **[架构重构与工程设计指南](docs/ARCHITECTURE_REFACTORING_GUIDE.md)** — 深模块原则与防腐接缝设计
