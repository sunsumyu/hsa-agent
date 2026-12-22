# Circuit Breaker & Artifact Versioning Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 实现分通道三态滑动时间窗熔断器（`SlidingWindowCircuitBreaker`，覆盖 `llm`、`clickhouse_sql`、`external_tool`）与统一产物版本注册表（`ArtifactVersionRegistry`，覆盖 `governance_policy`、`prompt`、`experience_memory`），并提供受 `HumanGate` 保护的回滚接口与 `AuditTrail` 审计联动。

**Architecture:** 在 `GovernancePolicy` 扩展 `circuit_breaker` 与 `artifact_versioning` 配置段；在 `app/core/governance/circuit_breaker.py` 实现环形时间桶 + 三态状态机（`CLOSED -> OPEN -> HALF_OPEN`）；在 `app/core/governance/artifact_versions.py` 实现 SQLite 元数据 + 本地 SHA-256 快照链；在 `HSASQLSecurityGateway` 与 `app/api/routes/governance.py` 接入联动与运维接口。

**Tech Stack:** Python 3.11+, FastAPI, Pydantic v2, SQLite (WAL), pytest

## Global Constraints

- 严格区分基础设施异常与预期安全/业务拦截：`SecurityViolationError`、权限拒绝、业务“零发现”绝不计入熔断故障率。
- 产物回滚必须校验 `sha256` 完整性，必须经过 `HumanGate`（`require_human_confirm("artifact_rollback")`）两步确认，并写入 `AuditTrail`。
- 所有新增运维路由必须登记在 `configs/governance_policy.yaml` 的 `ops_plane_routes`，确保 `tests/unit/egress` 全绿。
- 保持单文件 < 500 行、单函数 < 80 行，禁止使用 `except: pass`。

---

## File Structure

- Modify: `app/core/governance/policy_engine.py` — 新增 `CircuitBreakerPolicy`、`ArtifactVersioningPolicy` 并挂入 `GovernancePolicy`。
- Modify: `configs/governance_policy.yaml` — 新增 `circuit_breaker`、`artifact_versioning`、`artifact_rollback` 人工关卡与 3 个运维接口路由。
- Create: `app/core/governance/circuit_breaker.py` — `ChannelCircuitOpenError`、`SlidingWindowCircuitBreaker`、`CircuitBreakerRegistry` 与 `get_circuit_breakers()`。
- Create: `app/core/governance/artifact_versions.py` — `ArtifactVersionRecord`、`ArtifactVersionRegistry` 与 `get_artifact_registry()`。
- Modify: `domains/hsa/skills/sql/sql_security_gateway.py` — `execute_with_auto_heal` 接入 `clickhouse_sql` 熔断器（排除 `SecurityViolationError`）。
- Modify: `app/api/routes/governance.py` — 策略重载自动快照；新增 `/api/governance/circuit-breaker/reset`、`/api/governance/artifacts/{artifact_type}/{artifact_id}/versions`、`/api/governance/artifacts/rollback`。
- Create: `tests/unit/governance/test_circuit_breaker.py`
- Create: `tests/unit/governance/test_artifact_versions.py`
- Create: `tests/unit/governance/test_governance_ops_api.py`

---

### Task 1: 扩展 `GovernancePolicy`（`circuit_breaker` & `artifact_versioning` & 路由）

**Files:**
- Modify: `app/core/governance/policy_engine.py`
- Modify: `configs/governance_policy.yaml`
- Test: `tests/unit/governance/test_policy_engine.py`

- [ ] **Step 1: Write the failing test**

Append `test_circuit_breaker_and_artifact_versioning_policy_loaded` asserting `policy.circuit_breaker.window_min == 5`, `policy.circuit_breaker.error_rate == 0.2`, `policy.artifact_versioning.max_versions_per_artifact == 30`, and new routes in `ops_plane_routes`.

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/unit/governance/test_policy_engine.py::test_circuit_breaker_and_artifact_versioning_policy_loaded -o "addopts=" -v`

- [ ] **Step 3: Implement `CircuitBreakerPolicy` & `ArtifactVersioningPolicy` and update `configs/governance_policy.yaml`**

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/unit/governance/test_policy_engine.py -o "addopts=" -v`

- [ ] **Step 5: Commit**

```bash
git add app/core/governance/policy_engine.py configs/governance_policy.yaml tests/unit/governance/test_policy_engine.py
git commit -m "feat(governance): add circuit_breaker and artifact_versioning policy sections"
```

---

### Task 2: `SlidingWindowCircuitBreaker` 三态滑动窗熔断器

**Files:**
- Create: `app/core/governance/circuit_breaker.py`
- Test: `tests/unit/governance/test_circuit_breaker.py`

**Interfaces:**
- Produces: `CircuitState` (`CLOSED`, `OPEN`, `HALF_OPEN`), `ChannelCircuitOpenError`, `SlidingWindowCircuitBreaker`, `CircuitBreakerRegistry`, `get_circuit_breakers()`

- [ ] **Step 1: Write the failing test**

Test: `min_samples` cold-start guard; `error_rate` trip to `OPEN`; `ChannelCircuitOpenError` raised while `OPEN`; `cooldown_seconds` transition to `HALF_OPEN`; probe success -> `CLOSED`; probe failure -> `OPEN`; channel isolation (`clickhouse_sql` open does not affect `llm`); manual `reset()`.

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/unit/governance/test_circuit_breaker.py -o "addopts=" -v`

- [ ] **Step 3: Implement `app/core/governance/circuit_breaker.py`**

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/unit/governance/test_circuit_breaker.py -o "addopts=" -v`

- [ ] **Step 5: Commit**

```bash
git add app/core/governance/circuit_breaker.py tests/unit/governance/test_circuit_breaker.py
git commit -m "feat(governance): implement SlidingWindowCircuitBreaker with channel isolation"
```

---

### Task 3: `ArtifactVersionRegistry` 统一产物版本化与回滚

**Files:**
- Create: `app/core/governance/artifact_versions.py`
- Test: `tests/unit/governance/test_artifact_versions.py`

**Interfaces:**
- Produces: `ArtifactVersionRecord`, `ArtifactIntegrityError`, `ArtifactVersionRegistry`, `get_artifact_registry()`

- [ ] **Step 1: Write the failing test**

Test saving snapshots for `governance_policy`, `prompt`, `experience_memory`; verifying SHA-256 integrity; rejecting tampered snapshot file with `ArtifactIntegrityError`; rolling back `governance_policy` and `experience_memory` batch; pruning beyond `max_versions_per_artifact`.

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/unit/governance/test_artifact_versions.py -o "addopts=" -v`

- [ ] **Step 3: Implement `app/core/governance/artifact_versions.py`**

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/unit/governance/test_artifact_versions.py -o "addopts=" -v`

- [ ] **Step 5: Commit**

```bash
git add app/core/governance/artifact_versions.py tests/unit/governance/test_artifact_versions.py
git commit -m "feat(governance): implement ArtifactVersionRegistry with SHA-256 rollback"
```

---

### Task 4: 链路联动（SQL 熔断 + 策略快照 + 运维回滚/复位接口）

**Files:**
- Modify: `domains/hsa/skills/sql/sql_security_gateway.py`
- Modify: `app/api/routes/governance.py`
- Test: `tests/unit/governance/test_governance_ops_api.py`

- [ ] **Step 1: Write the failing test**

Test: `execute_with_auto_heal` records infrastructure errors in `clickhouse_sql` breaker while `SecurityViolationError` does NOT count toward failure rate; `POST /api/governance/circuit-breaker/reset` resets channel; `GET /api/governance/artifacts/.../versions` & `POST /api/governance/artifacts/rollback` (requires `require_human_confirm("artifact_rollback")`, returns `202` without token and `200` with token, records `AuditTrail`).

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/unit/governance/test_governance_ops_api.py -o "addopts=" -v`

- [ ] **Step 3: Implement SQL breaker integration & governance ops endpoints**

- [ ] **Step 4: Run full governance + egress suite and static audit**

Run: `pytest tests/unit/governance tests/unit/egress -o "addopts=" -v`
Run: `python scripts/code_quality_audit.py`

- [ ] **Step 5: Commit**

```bash
git add domains/hsa/skills/sql/sql_security_gateway.py app/api/routes/governance.py tests/unit/governance/test_governance_ops_api.py
git commit -m "feat(governance): wire circuit breaker and artifact rollback ops endpoints"
```
