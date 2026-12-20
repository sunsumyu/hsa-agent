# 独立实战项目 2：销售与营销（CRM）Agent（基于 Argus 通用底座，零耦合）

本目录是一个**完全独立可运行**的销售与营销（CRM）Agent，严格遵循「**基于通用 Argus 底座、零反向耦合**」架构：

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
| 规则配置 | `config/crm_rules.yaml` | 声明成本底价红线、7 折总监审批阈值、100 人群发主管阈值、合规禁用话术黑名单 |
| 符号门禁 | `crm_gates.py` | 继承 `cores.base.BaseRuleEngine` 与 `BaseSymbolicGate`（`QuoteSymbolicGate` / `CampaignSymbolicGate` / `CRMClaimGate`） |
| 销售规范知识库 | `data/playbooks.yaml` + `crm_rag.py` | 8 条定价/审批/SLA/合规规范 + Okapi BM25 混合检索 + `[CITE:PB-xxx]` 引用核验 |
| 图编排器 | `crm_graph.py` | 继承 `BaseCognitiveState` 的 4 节点 LangGraph `StateGraph`（`ALIGNER → PLANNER → EXECUTOR → REPORTER`）+ 结构化工具规划器 |
| 持久化 | `crm_storage.py` | SQLite 线索归属隔离、价格表与成本底价、报价草稿、退订名单、一次性审批令牌、SHA-256 审计链 |
| API 与工作台 | `crm_api.py` + `workbench.html` | FastAPI 服务、`POST /crm/chat/stream`（Argus `EgressGate` 分级 SSE）与内置 HTML 工作台 |
| 可选插件适配 | `domain_plugin.py` | 实现 Argus `DomainPlugin` 契约，可按需挂载进 `DomainRegistry` |

---

## 快速启动与验收

### 1. 运行全量测试（零外部依赖、零 Token 消耗）

```powershell
python -m pytest tutorial/projects/sales-crm -o "addopts=" -q
```

### 2. 启动 HTTP 服务与内置工作台

```powershell
$env:CRM_ADMIN_TOKEN = "my-crm-admin-token"
# 可选：接入真实 OpenAI 兼容模型（不设则自动走确定性规划与模板兜底）
# $env:CRM_LLM_BASE_URL = "https://api.openai.com/v1"
# $env:CRM_LLM_API_KEY  = "sk-..."
# $env:CRM_LLM_MODEL    = "gpt-4o-mini"
python -m uvicorn crm_api:app --app-dir tutorial/projects/sales-crm --port 8011
```

启动后访问工作台：`http://127.0.0.1:8011/crm/workbench`

### 3. 命令行交互

```powershell
python tutorial/projects/sales-crm/crm_cli.py --user rep-1 --session s-1
```
