# 独立实战项目 3：研发与 IT 运维 Agent（基于 Argus 通用底座，零耦合）

本目录是一个**完全独立可运行**的研发与 IT 运维 Agent，严格遵循「**基于通用 Argus 底座、零反向耦合**」架构：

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
| 规则配置 | `config/ops_rules.yaml` | 声明高危破坏命令正则黑名单、生产只读白名单、凭据脱敏正则 |
| 符号门禁 | `ops_gates.py` | 继承 `cores.base.BaseRuleEngine` 与 `BaseSymbolicGate`（`OpsCommandSymbolicGate` / `OpsSecretScrubGate`） |
| 排障手册库 | `data/runbooks.yaml` + `ops_rag.py` | 8 篇 SRE Runbook + Okapi BM25 混合检索 + `[CITE:RB-xxx]` 引用核验 |
| 图编排器 | `ops_graph.py` | 继承 `BaseCognitiveState` 的 4 节点 LangGraph `StateGraph`（`ALIGNER → PLANNER → EXECUTOR → REPORTER`）+ 结构化运维规划器 |
| 持久化 | `ops_storage.py` | SQLite 告警、命令执行记录、会话隔离、一次性值班审批令牌、SHA-256 审计链 |
| API 与工作台 | `ops_api.py` + `workbench.html` | FastAPI 服务、`POST /ops/chat/stream`（Argus `EgressGate` 分级 SSE）与内置 HTML 工作台 |
| 可选插件适配 | `domain_plugin.py` | 实现 Argus `DomainPlugin` 契约，可按需挂载进 `DomainRegistry` |

---

## 快速启动与验收

### 1. 运行全量测试（零外部依赖、零 Token 消耗）

```powershell
python -m pytest tutorial/projects/devops-it -o "addopts=" -q
```

### 2. 启动 HTTP 服务与内置工作台

```powershell
$env:OPS_ADMIN_TOKEN = "my-ops-admin-token"
# 可选：接入真实 OpenAI 兼容模型（不设则自动走确定性规划与模板兜底）
# $env:OPS_LLM_BASE_URL = "https://api.openai.com/v1"
# $env:OPS_LLM_API_KEY  = "sk-..."
# $env:OPS_LLM_MODEL    = "gpt-4o-mini"
python -m uvicorn ops_api:app --app-dir tutorial/projects/devops-it --port 8012
```

启动后访问工作台：`http://127.0.0.1:8012/ops/workbench`

### 3. 命令行交互

```powershell
python tutorial/projects/devops-it/ops_cli.py --user eng-1 --session s-1
```
