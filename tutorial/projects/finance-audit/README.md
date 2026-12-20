# 独立实战项目 4：财务与审计 Agent（基于 Argus 通用底座，零耦合）

本目录是一个**完全独立可运行**的财务与审计 Agent，严格遵循「**基于通用 Argus 底座、零反向耦合**」架构：

- **单向复用通用底座**：
  - `cores/base.py`：`BaseCognitiveState`、`BaseSymbolicGate`、`GateResult`、`BaseRuleEngine`（YAML 规则引擎 + SHA-256 `config_hash`）
  - `cores/domains/registry.py`：`DomainPlugin`、`DomainEgressSpec`（可选挂载适配器）
  - `app/api/egress/`：`EgressGate`、`Audience`、`ContentClass`、`OutboundItem`、`Transport.TYPED_SSE`、`filter_answer_text`
  - `langgraph`：`StateGraph` + `MemorySaver` Checkpointer
- **零反向耦合**：不修改 `app/` 或 `cores/` 任何代码，不导入 `domains/hsa/` 或 `domains/legal/`。

---

## 核心文件架构

| 模块 | 文件 | 职责 |
| :--- | :--- | :--- |
| 规则配置 | `config/fin_rules.yaml` | 声明发票抬头红线、差旅审批单号要求、5000 元单笔阈值与违规财务承诺黑名单 |
| 符号门禁 | `fin_gates.py` | 继承 `cores.base.BaseRuleEngine` 与 `BaseSymbolicGate`（`ExpenseRowSymbolicGate` / `FinClaimGate`） |
| 财务制度库 | `data/fin_policies.yaml` + `fin_rag.py` | 6 条报销/发票/对账/审计制度 + Okapi BM25 混合检索 + `[CITE:FIN-xxx]` 引用核验 |
| 图编排器 | `fin_graph.py` | 继承 `BaseCognitiveState` 的 4 节点 LangGraph `StateGraph`（`ALIGNER → PLANNER → EXECUTOR → REPORTER`）+ 结构化规划器 |
| 对账与审计 | `plugin.py` / `audit_log.py` / `rules.py` / `service.py` | 整数分确定性对账、剥离 `summary` 尾行、重复发票冲突拦截、SHA-256 防篡改审计链 |
| API 与工作台 | `fin_api.py` + `workbench.html` | FastAPI 服务、`POST /fin/chat/stream`（Argus `EgressGate` 分级 SSE）与内置 HTML 工作台 |
| 可选插件适配 | `domain_plugin.py` | 实现 Argus `DomainPlugin` 契约，可按需挂载进 `DomainRegistry` |

---

## 快速启动与验收

### 1. 运行全量测试（零外部依赖、零 Token 消耗）

```powershell
python -m pytest tutorial/projects/finance-audit -o "addopts=" -q
```

### 2. 启动 HTTP 服务与内置工作台

```powershell
$env:FIN_ADMIN_TOKEN = "my-fin-admin-token"
# 可选：接入真实 OpenAI 兼容模型（不设则自动走确定性规划与模板兜底）
# $env:FIN_LLM_BASE_URL = "https://api.openai.com/v1"
# $env:FIN_LLM_API_KEY  = "sk-..."
# $env:FIN_LLM_MODEL    = "gpt-4o-mini"
python -m uvicorn fin_api:app --app-dir tutorial/projects/finance-audit --port 8013
```

启动后访问工作台：`http://127.0.0.1:8013/fin/workbench`

### 3. 命令行交互

```powershell
python tutorial/projects/finance-audit/cli.py tutorial/projects/finance-audit/data/sample.csv
```
