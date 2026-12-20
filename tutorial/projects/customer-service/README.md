# 独立实战项目 1：客服与售后 Agent（基于 Argus 通用底座，零耦合）

本目录是一个**完全独立可运行**的客服与售后 Agent，严格遵循「**基于通用 Argus 底座、零反向耦合**」架构：

- **单向复用通用底座**：
  - `cores/base.py`：`BaseCognitiveState`、`BaseSymbolicGate`、`GateResult`、`BaseRuleEngine`（YAML 规则引擎 + SHA-256 `config_hash`）
  - `cores/domains/registry.py`：`DomainPlugin`、`DomainEgressSpec`（可选挂载适配器）
  - `app/api/egress/`：`EgressGate`、`Audience`、`ContentClass`、`OutboundItem`、`Transport.TYPED_SSE`、`filter_answer_text`
  - `langgraph`：`StateGraph` + `MemorySaver` Checkpointer
- **零反向耦合**：不修改 `app/` 或 `cores/` 任何一行代码，不导入 `domains/hsa/` 或 `domains/legal/`。

---

## 核心文件架构

| 模块 | 文件 | 职责 |
| :--- | :--- | :--- |
| 规则配置 | `config/cs_rules.yaml` | 声明禁退品类、7/15 天窗口、余额上限、500 元大额审批阈值与防乱承诺黑名单 |
| 符号门禁 | `cs_gates.py` | 继承 `cores.base.BaseRuleEngine` 与 `BaseSymbolicGate`，输出 `GateResult` 与 `config_hash` |
| 政策知识库 | `data/policies.yaml` + `policy_rag.py` | 10 条权威售后政策 + Okapi BM25 混合检索 + `[CITE:P-xxx]` 引用核验 |
| 图编排器 | `cs_graph.py` | 继承 `BaseCognitiveState` 的 5 节点 LangGraph `StateGraph`（`ALIGNER → PLANNER → EXECUTOR → HUMAN_APPROVAL → REPORTER`）+ 结构化工具规划器 |
| 持久化与工具 | `storage.py` / `orders.py` / `plugin.py` / `audit_trail.py` | SQLite 订单/余额原子扣减、会话隔离、工单表、一次性审批令牌、幂等流水、SHA-256 哈希链审计 |
| API 与流式出口 | `api.py` + `workbench.html` | FastAPI 服务、`POST /cs/chat/stream`（Argus `EgressGate` 受众分级 SSE）与内置 HTML 工作台 |
| 可选插件适配 | `domain_plugin.py` | 实现 Argus `DomainPlugin` 契约，可按需注册进 `DomainRegistry` |

---

## 快速启动与验收

### 1. 运行全量测试（零外部依赖、零 Token 消耗）

```powershell
python -m pytest tutorial/projects/customer-service -o "addopts=" -q
```

### 2. 启动 HTTP 服务与内置工作台

```powershell
$env:CS_ADMIN_TOKEN = "my-secret-admin-token"
# 可选：接入真实 OpenAI 兼容模型（不设则自动走确定性规划与模板兜底）
# $env:CS_LLM_BASE_URL = "https://api.openai.com/v1"
# $env:CS_LLM_API_KEY  = "sk-..."
# $env:CS_LLM_MODEL    = "gpt-4o-mini"
python -m uvicorn api:app --app-dir tutorial/projects/customer-service --port 8010
```

启动后访问工作台：`http://127.0.0.1:8010/cs/workbench`

### 3. 命令行交互

```powershell
python tutorial/projects/customer-service/cli.py --user u1 --session s-1
```

### 4. API 端点清单

| 方法与路径 | 受众 | 说明 |
| :--- | :--- | :--- |
| `GET /cs/health` | 公开 | 健康检查（返回 `rule_config_hash`、`policy_count`、`llm_enabled`） |
| `GET /cs/workbench` | 公开 | 独立 HTML 工作台（SSE 实时流 + 审批令牌 + 审计验链） |
| `POST /cs/chat` | 用户面 | 同步 JSON 对话（正文经 Argus `filter_answer_text` 过滤） |
| `POST /cs/chat/stream` | 分级 SSE | 强类型 SSE 流（普通用户隐藏 `thought`/`action`，携带 `CS_ADMIN_TOKEN` 可见全链路） |
| `POST /cs/approvals/issue` | 管理员 | 签发大额退款一次性审批令牌 |
| `GET /cs/tickets` | 管理员 | 查询人工复核工单 |
| `GET /cs/audit/verify` | 管理员 | 校验 SHA-256 哈希链审计日志完整性 |
| `GET /cs/rules` | 管理员 | 查看已加载 YAML 规则集与 `config_hash` |
