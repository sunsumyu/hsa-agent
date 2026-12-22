# Unified Audit Trail & Retention Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 建立全域 SQLite SHA-256 防篡改审计账本（`app/core/governance/audit_trail.py`），统一记录鉴权/权限拦截、SQL 执行、关键工具调用、人工关卡与高危写操作（含 PII 脱敏摘要与结果指针），支持管理员只读回放（`GET /api/audit/replay`）、链完整性校验（`GET /api/audit/verify`）以及基于“锚点归档法”的 `retention_days` 自动归档清理。

**Architecture:** 在 `GovernancePolicy` 扩展 `audit` 策略段；在 `app/core/governance/audit_trail.py` 实现线程安全异步防断链写入器与 `AuditRetentionJob`；在 `RouteGuard`、`PermissionManager`、`HumanGate` 与 `HSASQLSecurityGateway` 接入轻量埋点；在 `app/api/routes/governance.py` 新增 `/api/audit/replay` 与 `/api/audit/verify`（登记为 `OPS_PLANE`）。

**Tech Stack:** Python 3.11+, SQLite (WAL), FastAPI, Pydantic v2, pytest

## Global Constraints

- 所有入账字段必须先经 `PIISanitizer.sanitize` 脱敏并按 `summary_max_chars` 截断，绝不落盘原始身份证/手机号/凭据或 SQL 明细数据行。
- `/api/audit/replay` 与 `/api/audit/verify` 必须登记在 `ops_plane_routes`，非管理员一律返回 `403`，且回放只读不重跑 LLM/SQL。
- 过期归档必须使用「锚点归档法」更新创世锚点后再删行，保证剩余链路 `verify_chain()` 仍为 `valid=True`。

---

## File Structure

- Modify: `app/core/governance/policy_engine.py` — 新增 `AuditPolicy` 并挂入 `GovernancePolicy`。
- Modify: `configs/governance_policy.yaml` — 新增 `audit` 配置段与 `/api/audit/replay`、`/api/audit/verify` 到 `ops_plane_routes`。
- Create: `app/core/governance/audit_trail.py` — `AuditEntry`、`ChainVerificationResult`、`AuditTrail`、`AuditRetentionJob` 与全局单例 `get_audit_trail()`。
- Modify: `app/api/egress/route_guard.py` — 记录 `auth_deny`。
- Modify: `app/core/permission_manager.py` — 记录 `permission_deny`。
- Modify: `app/core/governance/human_gate.py` — 记录 `human_gate` 与 `api_write`。
- Modify: `domains/hsa/skills/sql/sql_execution.py`（或 `sql_security_gateway.py`） — 记录 `sql_exec`（含 `sql_hash`）。
- Modify: `app/api/routes/governance.py` — 新增 `GET /api/audit/replay` 与 `GET /api/audit/verify`。
- Modify: `tests/unit/egress/test_route_plane_guard.py`（如有新增路由需同步断言）。
- Create: `tests/unit/governance/test_audit_trail_core.py`
- Create: `tests/unit/governance/test_audit_retention.py`
- Create: `tests/unit/governance/test_audit_replay_api.py`

---

### Task 1: 扩展 `GovernancePolicy.audit` 策略模型

**Files:**
- Modify: `app/core/governance/policy_engine.py`
- Modify: `configs/governance_policy.yaml`
- Test: `tests/unit/governance/test_policy_engine.py`

- [ ] **Step 1: Write the failing test**

Append `test_audit_policy_loaded_from_default_yaml` to `tests/unit/governance/test_policy_engine.py` asserting `policy.audit.enabled is True`, `policy.audit.retention_days == 180`, and `"/api/audit/replay"` in `ops_plane_routes`.

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/unit/governance/test_policy_engine.py::test_audit_policy_loaded_from_default_yaml -o "addopts=" -v`

- [ ] **Step 3: Implement `AuditPolicy` & update `configs/governance_policy.yaml`**

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/unit/governance/test_policy_engine.py tests/unit/egress -o "addopts=" -v`

- [ ] **Step 5: Commit**

```bash
git add app/core/governance/policy_engine.py configs/governance_policy.yaml tests/unit/governance/test_policy_engine.py
git commit -m "feat(governance): add audit policy section to GovernancePolicy"
```

---

### Task 2: 全域 `AuditTrail` 哈希链核心与异步防断链写入

**Files:**
- Create: `app/core/governance/audit_trail.py`
- Test: `tests/unit/governance/test_audit_trail_core.py`

**Interfaces:**
- Produces: `AuditEntry`, `ChainVerificationResult`, `AuditTrail(db_path=...)` with `record(...)`, `flush()`, `query_session(session_id, limit)`, `verify_chain()`, `get_audit_trail()`

- [ ] **Step 1: Write the failing test**

Test PII sanitization (ID card / phone / api_key redacted), async `record()` + `flush()`, `verify_chain()` valid, and tampering any column in SQLite detected at exact `broken_at_seq`.

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/unit/governance/test_audit_trail_core.py -o "addopts=" -v`

- [ ] **Step 3: Implement `AuditTrail` in `app/core/governance/audit_trail.py`**

Use SQLite WAL + `queue.Queue` + background writer thread computing sequential `seq`, `prev_hash`, and SHA-256 `entry_hash` under single writer lock, plus `flush()` for deterministic sync in tests and shutdown.

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/unit/governance/test_audit_trail_core.py -o "addopts=" -v`

- [ ] **Step 5: Commit**

```bash
git add app/core/governance/audit_trail.py tests/unit/governance/test_audit_trail_core.py
git commit -m "feat(audit): implement unified SHA-256 hash-chained AuditTrail"
```

---

### Task 3: `AuditRetentionJob` 锚点归档清理

**Files:**
- Modify: `app/core/governance/audit_trail.py`
- Test: `tests/unit/governance/test_audit_retention.py`

- [ ] **Step 1: Write the failing test**

Insert old records (>180 days) and recent records, run `AuditRetentionJob.run(trail, retention_days=180, archive_dir=tmp_path)`, assert JSONL archive created, old rows deleted, Genesis Anchor updated, and `trail.verify_chain().valid is True`.

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/unit/governance/test_audit_retention.py -o "addopts=" -v`

- [ ] **Step 3: Implement `AuditRetentionJob` and Genesis Anchor support in `verify_chain()`**

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/unit/governance/test_audit_retention.py tests/unit/governance/test_audit_trail_core.py -o "addopts=" -v`

- [ ] **Step 5: Commit**

```bash
git add app/core/governance/audit_trail.py tests/unit/governance/test_audit_retention.py
git commit -m "feat(audit): add anchor-preserving AuditRetentionJob for 180-day archival"
```

---

### Task 4: 全链路埋点接入与管理员只读回放/验链接口

**Files:**
- Modify: `app/api/egress/route_guard.py`
- Modify: `app/core/permission_manager.py`
- Modify: `app/core/governance/human_gate.py`
- Modify: `domains/hsa/skills/sql/sql_security_gateway.py`
- Modify: `app/api/routes/governance.py`
- Test: `tests/unit/governance/test_audit_replay_api.py`

- [ ] **Step 1: Write the failing test**

Test `GET /api/audit/replay` & `GET /api/audit/verify` (403 for non-admin, 200 for admin returning timeline with `result_pointer` and `verify_chain()` status; verify `auth_deny` / `permission_deny` / `human_gate` events recorded).

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/unit/governance/test_audit_replay_api.py -o "addopts=" -v`

- [ ] **Step 3: Wire audit hooks & add `/api/audit/replay` and `/api/audit/verify`**

- [ ] **Step 4: Run full governance + egress suite**

Run: `pytest tests/unit/governance tests/unit/egress -o "addopts=" -v`

- [ ] **Step 5: Commit**

```bash
git add app/api/egress/route_guard.py app/core/permission_manager.py app/core/governance/human_gate.py domains/hsa/skills/sql/sql_security_gateway.py app/api/routes/governance.py tests/unit/governance/test_audit_replay_api.py
git commit -m "feat(audit): wire governance audit hooks and add admin replay/verify endpoints"
```
