# 子系统 2：人工关卡（`HumanGate`）设计规约

- **日期**：2026-12-15
- **状态**：待用户确认
- **前置依赖**：子系统 1（`configs/governance_policy.yaml` 与 `Principal` 上下文）
- **所属范围**：Argus-Agent 安全与治理四件套改造 — 子系统 2（人工关卡）

---

## 1. 背景与目标

当前项目的人工介入能力集中在两个图内局部实现，缺少全域统一声明与高危运维接口的确认护栏：
1. `domains/hsa/orchestration/agent_graph.py` 的 `human_approval_node` 通过 `TaskPool` 与状态标记挂起，但缺少统一的 TTL 超时拒绝与审批人角色校验。
2. `domains/legal/graph.py` 的 `human_evidence_node` 使用 LangGraph 原生 `interrupt()` 挂起，载荷结构与 HSA 不统一。
3. `POST /api/prompts/rollback`、`POST /api/memory/forget`、`POST /agent/sessions/cleanup`、`DELETE /agent/sessions/{session_id}` 等不可逆或高影响写操作接口尚无二次确认门槛。

**本子系统目标**：
- 在 `configs/governance_policy.yaml` 中统一声明 `human_gates`（`require_human_for`）策略清单。
- 建立单一门面 `HumanGate`（`app/core/governance/human_gate.py`），通过「图内 `interrupt()` 适配器 + API 两步确认令牌适配器」覆盖全部高风险与不可逆动作。
- 严格遵循 Fail-Closed：超时未确认、角色不足、令牌重放或请求参数被篡改时一律拒绝执行。

---

## 2. 策略声明与统一契约

### 2.1 `configs/governance_policy.yaml` 扩展

```yaml
human_gates:
  default_ttl_seconds: 300
  rules:
    - action_id: "hsa_high_risk_audit"
      target_type: "graph_node"
      min_role: "senior"
      ttl_seconds: 600
    - action_id: "legal_missing_evidence"
      target_type: "graph_node"
      min_role: "junior"
      ttl_seconds: 900
    - action_id: "prompt_rollback"
      target_type: "http_api"
      routes: [["POST", "/api/prompts/rollback"]]
      min_role: "admin"
      ttl_seconds: 180
    - action_id: "memory_forget"
      target_type: "http_api"
      routes: [["POST", "/api/memory/forget"]]
      min_role: "admin"
      ttl_seconds: 180
    - action_id: "session_cleanup_or_delete"
      target_type: "http_api"
      routes:
        - ["POST", "/agent/sessions/cleanup"]
        - ["DELETE", "/agent/sessions/{session_id}"]
      min_role: "senior"
      ttl_seconds: 180
```

### 2.2 `HumanGate` 核心数据结构（`app/core/governance/human_gate.py`）

- **`ApprovalPromptPayload`**：`action_id`、`risk_reason`、`summary`、`min_role`、`created_at`、`expires_at`。
- **`ApprovalDecision`**：`approved: bool`、`decided_by: str`、`decision_note: str`、`timed_out: bool = False`。
- **`ConfirmTokenRecord`**：`token_id`、`action_id`、`user_id`、`payload_hash`、`expires_at`、`consumed: bool`。

---

## 3. 双通道执行流

### 3.1 通道一：图内节点（`HumanGate.request_graph_approval`）

1. 读取 `human_gates` 规则，构造带 `expires_at` 的 `ApprovalPromptPayload`（HSA 场景同步提交 `TaskPool` 保持待办视图兼容）。
2. 调用 LangGraph 原生 `interrupt(payload.model_dump())` 挂起执行，由 Checkpointer 保存断点。
3. 通过 `Command(resume=...)` 恢复时依次核验：
   - **TTL 核验**：若 `now > expires_at`，直接返回 `ApprovalDecision(approved=False, timed_out=True)`，终止高风险分支。
   - **角色核验**：校验 `principal_context.role` 是否满足 `min_role`；不满足则拒绝放行。
   - **决议解析**：返回人工放行 / 补充条件 / 拒绝（或 Legal 显式跳过）决议。

### 3.2 通道二：高危 HTTP API（`ConfirmTokenStore` + `require_human_confirm`）

```text
Client ──(1. POST /api/prompts/rollback, 无 X-Confirm-Token)──▶ ConfirmGate
  ├─ 校验 principal.role >= min_role（不足直接 403）
  ├─ 计算 payload_hash = sha256(method + path + canonical_json(body))
  ├─ 签发一次性 confirm_token (绑定 user_id + payload_hash + expires_at)
  └─ 返回 202 Accepted: {requires_confirmation: true, confirm_token, expires_at, summary}

Client ──(2. 重发相同请求 + Header: X-Confirm-Token)──▶ ConfirmGate
  ├─ 校验 token 存在、未过期、未消费、user_id 一致、payload_hash 一致
  ├─ 原子消费 token（立即作废）
  └─ 放行至真实业务路由执行
```

---

## 4. 现有模块改造清单

| 模块 | 改造内容 |
| :--- | :--- |
| `domains/hsa/orchestration/agent_graph.py` | `human_approval_node` 接入 `HumanGate.request_graph_approval("hsa_high_risk_audit", ...)`；拒绝或超时路由至安全终止分支 |
| `domains/legal/graph.py` | `human_evidence_node` 接入 `HumanGate.request_graph_approval("legal_missing_evidence", ...)`，统一载荷与 TTL |
| `app/api/routes/prompts.py` | `/api/prompts/rollback` 挂载 `require_human_confirm("prompt_rollback")` |
| `app/api/routes/memory.py` | `/api/memory/forget` 挂载 `require_human_confirm("memory_forget")` |
| `app/api/routes/sessions.py` | `/agent/sessions/cleanup` 与 `DELETE /agent/sessions/{session_id}` 挂载 `require_human_confirm("session_cleanup_or_delete")` |

---

## 5. 错误处理与测试策略

### 5.1 Fail-Closed 错误语义
- 确认令牌缺失 → 返回 `202 Accepted`（仅签发确认请求，不执行变更）。
- 确认令牌不存在 / 已消费 / 已过期 / `payload_hash` 不一致 → 返回 `409 Conflict`。
- 确认令牌所属 `user_id` 与当前 `Principal` 不一致或角色不足 → 返回 `403 Forbidden`。

### 5.2 离线单测
- `tests/unit/governance/test_human_gate_api.py`：覆盖两步确认正常放行、重放攻击拦截、篡改请求体拦截、跨用户盗用令牌拦截、TTL 过期拦截。
- `tests/unit/governance/test_human_gate_graph.py`：覆盖 `interrupt()` / `Command(resume=...)` 的超时自动拒绝、低权限角色越权恢复拦截、正常审批流转。
