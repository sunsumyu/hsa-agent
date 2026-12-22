# Human Gate (`HumanGate`) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 在 `configs/governance_policy.yaml` 中统一声明 `human_gates`（`require_human_for`）策略清单，并实现 `HumanGate` 双通道人工确认网关（图内 `interrupt()` + TTL 自动拒绝；高危 HTTP API 两步确认令牌），覆盖 HSA、Legal 与高危运维写接口。

**Architecture:** 扩展 `GovernancePolicy` 增加 `human_gates` 模型；新增 `app/core/governance/human_gate.py` 封装 `ApprovalPromptPayload`、`ApprovalDecision`、`ConfirmTokenStore`（`payload_hash` + `user_id` + TTL 绑定与原子消费）和 `HumanGate`；通过 FastAPI 依赖/中间件挂载到高危写路由，并将 HSA/Legal 图内挂起节点统一接入 `HumanGate.request_graph_approval`。

**Tech Stack:** Python 3.11+, FastAPI, Pydantic v2, LangGraph (`interrupt`), pytest

## Global Constraints

- 严格遵守 Fail-Closed：确认令牌缺失返回 `202 Accepted`（不执行业务）；令牌过期/已消费/`payload_hash` 不匹配返回 `409 Conflict`；跨用户冒用或角色不足返回 `403 Forbidden`。
- 图内挂起超过 `ttl_seconds` 后恢复必须强制判定 `approved=False, timed_out=True`，终止高风险分支。
- 保持 `tests/unit/egress` 全量守卫测试通过。

---

## File Structure

- Modify: `configs/governance_policy.yaml` — 新增 `human_gates` 规则清单。
- Modify: `app/core/governance/policy_engine.py` — 新增 `HumanGateRule`、`HumanGatesPolicy` 并挂入 `GovernancePolicy`。
- Create: `app/core/governance/human_gate.py` — `ApprovalPromptPayload`、`ApprovalDecision`、`ConfirmTokenStore`、`HumanGate` 与 `require_human_confirm`。
- Modify: `app/api/routes/prompts.py:76-94` — `/api/prompts/rollback` 挂载 `require_human_confirm("prompt_rollback")`。
- Modify: `app/api/routes/memory.py:54-76` — `/api/memory/forget` 挂载 `require_human_confirm("memory_forget")`。
- Modify: `app/api/routes/sessions.py:142-162,202-216` — `/agent/sessions/cleanup` 与 `DELETE /agent/sessions/{session_id}` 挂载 `require_human_confirm("session_cleanup_or_delete")`。
- Modify: `domains/hsa/orchestration/agent_graph.py:261-288` — `human_approval_node` 接入 `HumanGate`。
- Modify: `domains/legal/graph.py:157-185` — `human_evidence_node` 接入 `HumanGate`。
- Create: `tests/unit/governance/test_human_gate_api.py`
- Create: `tests/unit/governance/test_human_gate_graph.py`

---

### Task 1: 扩展 `GovernancePolicy.human_gates` 策略模型

**Files:**
- Modify: `app/core/governance/policy_engine.py`
- Modify: `configs/governance_policy.yaml`
- Test: `tests/unit/governance/test_policy_engine.py`

**Interfaces:**
- Produces: `HumanGateRule`, `HumanGatesPolicy`, `GovernancePolicy.human_gates`

- [ ] **Step 1: Write the failing test**

Append to `tests/unit/governance/test_policy_engine.py`:
```python
def test_human_gates_loaded_from_default_policy():
    policy = PolicyEngine().policy
    rule_ids = {r.action_id for r in policy.human_gates.rules}
    assert {"hsa_high_risk_audit", "legal_missing_evidence", "prompt_rollback", "memory_forget", "session_cleanup_or_delete"} <= rule_ids
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/unit/governance/test_policy_engine.py::test_human_gates_loaded_from_default_policy -o "addopts=" -v`
Expected: FAIL with `AttributeError: 'GovernancePolicy' object has no attribute 'human_gates'`

- [ ] **Step 3: Write minimal implementation**

In `app/core/governance/policy_engine.py`, add `HumanGateRule` and `HumanGatesPolicy` and attach `human_gates: HumanGatesPolicy = Field(default_factory=HumanGatesPolicy)` to `GovernancePolicy`. Add the `human_gates` section to `configs/governance_policy.yaml`.

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/unit/governance/test_policy_engine.py -o "addopts=" -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add app/core/governance/policy_engine.py configs/governance_policy.yaml tests/unit/governance/test_policy_engine.py
git commit -m "feat(governance): add human_gates section to GovernancePolicy"
```

---

### Task 2: `HumanGate` 核心契约与 `ConfirmTokenStore`

**Files:**
- Create: `app/core/governance/human_gate.py`
- Test: `tests/unit/governance/test_human_gate_core.py`

**Interfaces:**
- Consumes: `get_governance_policy().human_gates`, `principal_context`
- Produces:
  - `ApprovalPromptPayload`
  - `ApprovalDecision`
  - `ConfirmTokenStore`
  - `HumanGate.evaluate_graph_resume(...) -> ApprovalDecision`

- [ ] **Step 1: Write the failing test**

```python
# tests/unit/governance/test_human_gate_core.py
import time
import pytest
from app.api.egress.contracts import Audience
from app.core.governance.human_gate import (
    ApprovalPromptPayload,
    ConfirmTokenError,
    ConfirmTokenStore,
    HumanGate,
)
from app.core.governance.principal import Principal


def test_confirm_token_lifecycle_and_tamper_rejection():
    store = ConfirmTokenStore()
    p = Principal("u1", "admin", "t1", Audience.ADMIN, "jwt")
    rec = store.issue(action_id="prompt_rollback", principal=p, payload_hash="abc123", ttl_seconds=60)

    # Wrong payload_hash rejected
    with pytest.raises(ConfirmTokenError) as exc_info:
        store.consume(rec.token_id, principal=p, payload_hash="tampered")
    assert exc_info.value.status_code == 409

    # Wrong user rejected
    other = Principal("u2", "admin", "t1", Audience.ADMIN, "jwt")
    with pytest.raises(ConfirmTokenError) as exc_info2:
        store.consume(rec.token_id, principal=other, payload_hash="abc123")
    assert exc_info2.value.status_code == 403

    # Valid consume succeeds once, replay fails
    consumed = store.consume(rec.token_id, principal=p, payload_hash="abc123")
    assert consumed.action_id == "prompt_rollback"
    with pytest.raises(ConfirmTokenError):
        store.consume(rec.token_id, principal=p, payload_hash="abc123")


def test_graph_resume_timeout_auto_rejects():
    gate = HumanGate()
    payload = ApprovalPromptPayload(
        action_id="hsa_high_risk_audit",
        risk_reason="high risk",
        summary="summary",
        min_role="senior",
        created_at=time.time() - 1000,
        expires_at=time.time() - 10,
    )
    decision = gate.evaluate_graph_resume(payload, resume_value="approve", principal=Principal("u1", "senior", "t1", Audience.END_USER, "jwt"))
    assert decision.approved is False
    assert decision.timed_out is True
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/unit/governance/test_human_gate_core.py -o "addopts=" -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'app.core.governance.human_gate'`

- [ ] **Step 3: Write minimal implementation**

Implement `ApprovalPromptPayload`, `ApprovalDecision`, `ConfirmTokenRecord`, `ConfirmTokenError`, `ConfirmTokenStore` (thread-safe, TTL pruning, `hmac`/UUID token generation, atomic single-use consume), `HumanGate`, and FastAPI dependency `require_human_confirm(action_id: str)` in `app/core/governance/human_gate.py`.

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/unit/governance/test_human_gate_core.py -o "addopts=" -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add app/core/governance/human_gate.py tests/unit/governance/test_human_gate_core.py
git commit -m "feat(governance): implement HumanGate core and ConfirmTokenStore"
```

---

### Task 3: 高危 HTTP API 挂载 `require_human_confirm`

**Files:**
- Modify: `app/api/routes/prompts.py:76-94`
- Modify: `app/api/routes/memory.py:54-76`
- Modify: `app/api/routes/sessions.py:142-162,202-216`
- Test: `tests/unit/governance/test_human_gate_api.py`

- [ ] **Step 1: Write the failing test**

Test `POST /api/prompts/rollback`, `POST /api/memory/forget`, `POST /agent/sessions/cleanup`, `DELETE /agent/sessions/{session_id}`:
1. First call without `X-Confirm-Token` returns `202` with `confirm_token` and does NOT invoke underlying service.
2. Second call with `X-Confirm-Token` and identical body executes and returns `200`.
3. Second call with modified body returns `409`.

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/unit/governance/test_human_gate_api.py -o "addopts=" -v`
Expected: FAIL (returns 200/404 directly on first call without `202` confirmation)

- [ ] **Step 3: Write minimal implementation**

Mount `Depends(require_human_confirm("<action_id>"))` on the 4 routes in `prompts.py`, `memory.py`, and `sessions.py`. Note: `require_human_confirm` returns an `HTTPException` or custom `Response`? In FastAPI, raising a custom exception registered on `app` (or handling inside a lightweight `require_human_confirm` dependency that raises `HumanConfirmationRequired` / `ConfirmTokenError` caught by an exception handler, OR checking inside `route_guard.py` for configured `human_gates.rules` with `target_type="http_api"`) works cleanly across ALL routers including standalone `APIRouter` tests! Using `Depends(require_human_confirm(...))` with FastAPI `HTTPException(status_code=202, detail=...)` or a registered exception handler — wait: `HTTPException(status_code=202, ...)` in FastAPI returns `202` with `{"detail": ...}` automatically even without an app-level exception handler! That makes `APIRouter` unit tests work out of the box.

- [ ] **Step 4: Run test and egress regression**

Run: `pytest tests/unit/governance/test_human_gate_api.py tests/unit/egress -o "addopts=" -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add app/api/routes/prompts.py app/api/routes/memory.py app/api/routes/sessions.py tests/unit/governance/test_human_gate_api.py
git commit -m "feat(api): enforce two-step human confirmation on high-risk write routes"
```

---

### Task 4: 统一 HSA 与 Legal 图内 HITL 节点接入 `HumanGate`

**Files:**
- Modify: `domains/hsa/orchestration/agent_graph.py:261-288`
- Modify: `domains/legal/graph.py:157-185`
- Test: `tests/unit/governance/test_human_gate_graph.py`

- [ ] **Step 1: Write the failing test**

Test `human_evidence_node` and `human_approval_node` via mocked `interrupt()` returning expired/rejected/approved values and verifying `timed_out` / `approved` handling.

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/unit/governance/test_human_gate_graph.py -o "addopts=" -v`
Expected: FAIL

- [ ] **Step 3: Write minimal implementation**

Wire `human_approval_node` (`hsa_high_risk_audit`) and `human_evidence_node` (`legal_missing_evidence`) to `human_gate.build_graph_payload(...)` and `human_gate.evaluate_graph_resume(...)`, preserving `TaskPool` submission in HSA and `_SKIP_HINTS` in Legal.

- [ ] **Step 4: Run full governance + egress suite**

Run: `pytest tests/unit/governance tests/unit/egress -o "addopts=" -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add domains/hsa/orchestration/agent_graph.py domains/legal/graph.py tests/unit/governance/test_human_gate_graph.py
git commit -m "feat(hitl): unify HSA and Legal graph human gates with TTL and role checks"
```
