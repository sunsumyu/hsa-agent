# Layered Permissions & Unified Policy Engine Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 将分散在代码中的角色工具权限、读写作用域、SQL 表白名单与 `EgressGate` 路由分面收口至 `configs/governance_policy.yaml`，并建立「JWT + 静态管理员令牌 + 本地回环开发模式」的双轨 `Principal` 身份上下文与全链路 Fail-Closed 门禁。

**Architecture:** 新增强类型 `GovernancePolicy`（Pydantic v2 `frozen=True`）及原子快照管理器；扩展 `app/api/egress/audience.py` 解析不可变 `Principal` 并通过中间件注入 `ContextVar`；保留 `PermissionManager`、`app/api/egress/policy.py`、`SQLASTSecurityAuditor` 与 `case_isolation.py` 对外门面不变，内部改为消费 `GovernancePolicy` 与 `principal_context`。

**Tech Stack:** Python 3.11+, FastAPI, Pydantic v2, PyYAML, PyJWT, sqlglot, pytest

## Global Constraints

- 严格遵守 `AGENTS.md`：不可绕过 `EgressGate` 出口单一通道，未登记路由默认按 `OPS_PLANE` 拒绝。
- `SQLASTSecurityAuditor.FORBIDDEN_NODES`（`Drop/Update/Delete/Alter/Create/Insert`）与堆叠分号物理拦截保持代码层硬锁定，不开放给 YAML 关闭。
- 策略加载与热重载严格 Fail-Closed：校验失败启动即报错，运行期重载失败保留旧快照，绝不清空或半加载。
- 所有单测必须零 LLM、零外部网络依赖，通过 `pytest tests/unit -o "addopts="` 可独立运行。

---

## File Structure

- Create: `configs/governance_policy.yaml` — 全域统一声明式权限、SQL 白名单与路由分面配置。
- Create: `app/core/governance/__init__.py` — 治理包导出入口。
- Create: `app/core/governance/policy_engine.py` — `GovernancePolicy` Pydantic 模型、YAML 加载校验、原子快照与热重载。
- Create: `app/core/governance/principal.py` — `Principal` 不可变主体契约与 `principal_context` 解析辅助。
- Modify: `app/core/context/context.py:12-19` — 新增 `principal_context: ContextVar[Optional[Any]]`。
- Modify: `app/api/egress/audience.py:23-99` — 扩展 `resolve_principal(request)` 双轨解析并兼容 `resolve_audience(request)`。
- Modify: `app/api/egress/policy.py:107-231` — 支持从 `GovernancePolicy.egress` 同步路由分面并保留 `USER_PLANE_ROUTES` / `OPS_PLANE_ROUTES` 兼容。
- Modify: `app/api/egress/route_guard.py:25-35` — 注入 `Principal` 上下文并在请求结束 `reset`，增加 `POST /api/governance/policy/reload` 路由。
- Modify: `app/core/permission_manager.py:16-70` — 优先读取 `principal_context.role`，新增 `is_scope_allowed` 与 `assert_tool_allowed`。
- Modify: `domains/hsa/skills/sql/sql_ast_security_auditor.py:83-160` — 从 `GovernancePolicy.sql` 读取 `allowed_tables` 与 `enforce_tenant_isolation`。
- Modify: `domains/legal/security/case_isolation.py:50-70` — `verify_case_access` 优先消费 `principal_context`。
- Create: `tests/unit/governance/test_policy_engine.py`
- Create: `tests/unit/governance/test_principal_auth.py`
- Create: `tests/unit/governance/test_permission_scopes.py`

---

### Task 1: `GovernancePolicy` 模型、`configs/governance_policy.yaml` 与原子热重载

**Files:**
- Create: `configs/governance_policy.yaml`
- Create: `app/core/governance/__init__.py`
- Create: `app/core/governance/policy_engine.py`
- Test: `tests/unit/governance/test_policy_engine.py`

**Interfaces:**
- Produces:
  - `RolePolicy(read_scope: FrozenSet[str], write_scope: FrozenSet[str], allowed_tools: FrozenSet[str])`
  - `GovernancePolicy(version, auth, roles, sql, egress)` (`frozen=True` Pydantic BaseModel)
  - `PolicyEngine.load_from_file(path: Path) -> GovernancePolicy`
  - `PolicyEngine.reload(path: Optional[Path] = None) -> GovernancePolicy`
  - `get_governance_policy() -> GovernancePolicy`

- [ ] **Step 1: Write the failing test**

```python
# tests/unit/governance/test_policy_engine.py
from pathlib import Path
import pytest
from app.core.governance.policy_engine import PolicyEngine, PolicyValidationError


def test_load_valid_policy_and_reject_conflicting_routes(tmp_path: Path):
    valid_yaml = tmp_path / "policy.yaml"
    valid_yaml.write_text(
        """
version: "1.0"
auth:
  jwt_algorithm: "HS256"
  require_jwt: false
  allow_loopback_dev: true
roles:
  junior:
    read_scope: ["schema"]
    write_scope: ["audit_notes"]
    allowed_tools: ["list_tables"]
  senior:
    read_scope: ["schema", "clickhouse_readonly"]
    write_scope: ["audit_notes"]
    allowed_tools: ["list_tables", "execute_audit_sql"]
  admin:
    read_scope: ["*"]
    write_scope: ["*"]
    allowed_tools: ["*"]
sql:
  allowed_tables: ["dwd_settlement"]
  enforce_tenant_isolation: true
egress:
  user_plane_routes:
    - ["POST", "/agent/chat"]
  ops_plane_routes:
    - ["POST", "/api/prompts/rollback"]
""",
        encoding="utf-8",
    )
    engine = PolicyEngine(valid_yaml)
    assert engine.policy.roles["junior"].allowed_tools == frozenset({"list_tables"})

    bad_yaml = tmp_path / "bad.yaml"
    bad_yaml.write_text(
        """
version: "1.0"
roles:
  junior: {read_scope: [], write_scope: [], allowed_tools: []}
egress:
  user_plane_routes: [["POST", "/agent/chat"]]
  ops_plane_routes: [["POST", "/agent/chat"]]
""",
        encoding="utf-8",
    )
    with pytest.raises(PolicyValidationError):
        engine.reload(bad_yaml)
    assert engine.policy.egress.user_plane_routes == (("POST", "/agent/chat"),)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/unit/governance/test_policy_engine.py -o "addopts=" -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'app.core.governance'`

- [ ] **Step 3: Write minimal implementation**

Create `app/core/governance/__init__.py`:
```python
"""Governance core package."""
```

Create `app/core/governance/policy_engine.py`:
```python
"""Unified declarative governance policy engine with atomic fail-closed reload."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Dict, FrozenSet, List, Optional, Tuple

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

_DEFAULT_POLICY_PATH = Path("configs/governance_policy.yaml")


class PolicyValidationError(ValueError):
    """Raised when governance policy YAML fails schema or invariant validation."""


class AuthPolicy(BaseModel):
    model_config = ConfigDict(frozen=True)
    jwt_algorithm: str = "HS256"
    require_jwt: bool = False
    allow_loopback_dev: bool = True


class RolePolicy(BaseModel):
    model_config = ConfigDict(frozen=True)
    read_scope: FrozenSet[str] = Field(default_factory=frozenset)
    write_scope: FrozenSet[str] = Field(default_factory=frozenset)
    allowed_tools: FrozenSet[str] = Field(default_factory=frozenset)


class SQLPolicy(BaseModel):
    model_config = ConfigDict(frozen=True)
    allowed_tables: FrozenSet[str] = Field(default_factory=frozenset)
    enforce_tenant_isolation: bool = True


class EgressPolicyConfig(BaseModel):
    model_config = ConfigDict(frozen=True)
    user_plane_routes: Tuple[Tuple[str, str], ...] = ()
    ops_plane_routes: Tuple[Tuple[str, str], ...] = ()

    @model_validator(mode="after")
    def _check_disjoint_routes(self) -> "EgressPolicyConfig":
        overlap = set(self.user_plane_routes) & set(self.ops_plane_routes)
        if overlap:
            raise ValueError(f"Routes cannot exist in both user_plane and ops_plane: {sorted(overlap)}")
        return self


class GovernancePolicy(BaseModel):
    model_config = ConfigDict(frozen=True)
    version: str = "1.0"
    auth: AuthPolicy = Field(default_factory=AuthPolicy)
    roles: Dict[str, RolePolicy]
    sql: SQLPolicy = Field(default_factory=SQLPolicy)
    egress: EgressPolicyConfig = Field(default_factory=EgressPolicyConfig)


class PolicyEngine:
    """Thread-safe policy loader holding an immutable GovernancePolicy snapshot."""

    def __init__(self, path: Optional[Path] = None) -> None:
        self._path = Path(path or _DEFAULT_POLICY_PATH)
        self._lock = threading.Lock()
        self._policy = self.load_from_file(self._path)

    @property
    def policy(self) -> GovernancePolicy:
        return self._policy

    @staticmethod
    def load_from_file(path: Path) -> GovernancePolicy:
        try:
            raw = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
            return GovernancePolicy.model_validate(raw)
        except Exception as exc:
            raise PolicyValidationError(f"Invalid governance policy {path}: {exc}") from exc

    def reload(self, path: Optional[Path] = None) -> GovernancePolicy:
        target = Path(path or self._path)
        candidate = self.load_from_file(target)
        with self._lock:
            self._policy = candidate
            self._path = target
        return candidate


_ENGINE: Optional[PolicyEngine] = None
_ENGINE_LOCK = threading.Lock()


def get_policy_engine() -> PolicyEngine:
    global _ENGINE
    if _ENGINE is None:
        with _ENGINE_LOCK:
            if _ENGINE is None:
                _ENGINE = PolicyEngine()
    return _ENGINE


def get_governance_policy() -> GovernancePolicy:
    return get_policy_engine().policy
```

Create `configs/governance_policy.yaml` migrating the current routes from `app/api/egress/policy.py` and tools from `app/core/permission_manager.py`:
```yaml
version: "1.0"
auth:
  jwt_algorithm: "HS256"
  require_jwt: false
  allow_loopback_dev: true

roles:
  junior:
    read_scope: ["schema", "kb", "law_db", "audit_notes"]
    write_scope: ["audit_notes"]
    allowed_tools:
      - "list_tables"
      - "get_table_schema"
      - "lookup_medical_schema"
      - "check_audit_governance"
      - "search_expert_knowledge"
      - "audit_medical_rule"
      - "query_law_database"
      - "query_knowledge_base"
      - "write_audit_note"
      - "read_all_audit_notes"
      - "clear_audit_notes"
  senior:
    read_scope: ["schema", "kb", "law_db", "audit_notes", "clickhouse_readonly"]
    write_scope: ["audit_notes"]
    allowed_tools:
      - "list_tables"
      - "get_table_schema"
      - "lookup_medical_schema"
      - "check_audit_governance"
      - "search_expert_knowledge"
      - "audit_medical_rule"
      - "query_law_database"
      - "query_knowledge_base"
      - "run_anomaly_detection"
      - "federated_graph_sideloader"
      - "execute_audit_sql"
      - "write_audit_note"
      - "read_all_audit_notes"
      - "clear_audit_notes"
  admin:
    read_scope: ["*"]
    write_scope: ["*", "prompt_versions", "memory_admin", "governance_policy"]
    allowed_tools: ["*"]

sql:
  allowed_tables: []
  enforce_tenant_isolation: true

egress:
  user_plane_routes:
    - ["POST", "/agent/chat"]
    - ["POST", "/agent/feedback"]
    - ["GET", "/agent/history"]
    - ["GET", "/agent/models"]
    - ["GET", "/agent/sessions"]
    - ["GET", "/agent/sessions/clusters"]
    - ["POST", "/agent/sessions/cleanup"]
    - ["GET", "/agent/sessions/{session_id}"]
    - ["PATCH", "/agent/sessions/{session_id}"]
    - ["DELETE", "/agent/sessions/{session_id}"]
    - ["POST", "/agent/sessions/{session_id}/regenerate-title"]
    - ["POST", "/agent/sessions/{session_id}/organize"]
    - ["GET", "/agent/sessions/{session_id}/topics"]
    - ["POST", "/agent/sessions/{session_id}/split"]
    - ["POST", "/agent/update_state"]
    - ["GET", "/agent/citations/{citation_id}"]
    - ["GET", "/agent/knowledge-base/files/{filename}"]
    - ["GET", "/api/v1/streams/{stream_id}/resume"]
  ops_plane_routes:
    - ["POST", "/agent/sessions/backfill"]
    - ["POST", "/agent/models/probe"]
    - ["GET", "/agent/statistics"]
    - ["GET", "/agent/metrics"]
    - ["GET", "/agent/trajectory"]
    - ["GET", "/agent/trace"]
    - ["POST", "/agent/fork"]
    - ["GET", "/palace/graph"]
    - ["GET", "/palace/timeline"]
    - ["GET", "/palace/conflicts"]
    - ["POST", "/palace/conflicts/resolve"]
    - ["GET", "/api/memory/stats"]
    - ["GET", "/api/memory/summary"]
    - ["POST", "/api/memory/forget"]
    - ["GET", "/api/memory/cache-stats"]
    - ["GET", "/api/usage/stats"]
    - ["GET", "/api/usage/ppio-billing"]
    - ["POST", "/api/usage/reset-blacklists"]
    - ["GET", "/api/prompts/list"]
    - ["GET", "/api/prompts/{prompt_id}/details"]
    - ["GET", "/api/prompts/{prompt_id}/history"]
    - ["POST", "/api/prompts/save"]
    - ["POST", "/api/prompts/rollback"]
    - ["GET", "/api/prompts/compare"]
    - ["GET", "/api/eval/datasets"]
    - ["GET", "/api/eval/runs"]
    - ["GET", "/api/eval/runs/{run_id}"]
    - ["DELETE", "/api/eval/runs/{run_id}"]
    - ["GET", "/api/eval/runs/{run_id}/export"]
    - ["POST", "/api/eval/runs"]
    - ["GET", "/api/eval/jobs/{job_id}"]
    - ["GET", "/api/eval/compare"]
    - ["GET", "/api/eval/runtime-telemetry"]
    - ["POST", "/api/eval/import-baseline"]
    - ["GET", "/api/capabilities"]
    - ["POST", "/api/capabilities/{capability_id}/mount"]
    - ["POST", "/api/capabilities/{capability_id}/unmount"]
    - ["POST", "/api/capabilities/{capability_id}/test-isolated"]
    - ["POST", "/api/capabilities/{capability_id}/ab-compare"]
    - ["GET", "/api/trajectory/timeline"]
    - ["POST", "/api/trajectory/runtime-checkpoint"]
    - ["POST", "/api/governance/policy/reload"]
```

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/unit/governance/test_policy_engine.py -o "addopts=" -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add configs/governance_policy.yaml app/core/governance/__init__.py app/core/governance/policy_engine.py tests/unit/governance/test_policy_engine.py
git commit -m "feat(governance): add declarative YAML GovernancePolicy engine"
```

---

### Task 2: `Principal` 身份主体与 JWT/回环双轨解析

**Files:**
- Create: `app/core/governance/principal.py`
- Modify: `app/core/context/context.py:12-19`
- Modify: `app/api/egress/audience.py:23-99`
- Test: `tests/unit/governance/test_principal_auth.py`

**Interfaces:**
- Consumes: `get_governance_policy().auth`, `Audience` (`app/api/egress/contracts.py`)
- Produces:
  - `Principal(user_id: str, role: str, tenant_id: str, audience: Audience, auth_source: str)`
  - `principal_context: ContextVar[Optional[Principal]]`
  - `resolve_principal(request: Any) -> Principal`

- [ ] **Step 1: Write the failing test**

```python
# tests/unit/governance/test_principal_auth.py
from types import SimpleNamespace
import jwt
from app.api.egress.audience import resolve_audience, resolve_principal
from app.api.egress.contracts import Audience


def _req(headers=None, host="127.0.0.1"):
    return SimpleNamespace(headers=headers or {}, client=SimpleNamespace(host=host))


def test_jwt_principal_and_forged_header_rejection(monkeypatch):
    monkeypatch.setenv("ARGUS_JWT_SECRET", "unit-test-secret-key-32bytes-min!!")
    monkeypatch.delenv("ARGUS_ADMIN_TOKEN", raising=False)

    token = jwt.encode({"sub": "u1", "role": "admin", "tenant_id": "t_3301"}, "unit-test-secret-key-32bytes-min!!", algorithm="HS256")
    p = resolve_principal(_req(headers={"authorization": f"Bearer {token}"}),)
    assert p.user_id == "u1"
    assert p.role == "admin"
    assert p.tenant_id == "t_3301"
    assert p.audience is Audience.ADMIN
    assert p.auth_source == "jwt"

    # Bad signature must fail-closed to END_USER even from loopback
    bad = resolve_principal(_req(headers={"authorization": "Bearer invalid.jwt.token", "x-user-role": "admin"}))
    assert bad.audience is Audience.END_USER
    assert bad.auth_source == "anonymous"
    assert resolve_audience(_req(headers={"x-user-role": "admin"})) is Audience.END_USER
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/unit/governance/test_principal_auth.py -o "addopts=" -v`
Expected: FAIL with `ImportError: cannot import name 'resolve_principal'`

- [ ] **Step 3: Write minimal implementation**

Create `app/core/governance/principal.py`:
```python
"""Immutable request Principal contract."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from app.api.egress.contracts import Audience

AuthSource = Literal["jwt", "admin_token", "loopback_dev", "anonymous"]


@dataclass(frozen=True)
class Principal:
    user_id: str
    role: str
    tenant_id: str
    audience: Audience
    auth_source: AuthSource
```

Modify `app/core/context/context.py` (append after `trace_context`):
```python
from typing import Any
principal_context: ContextVar[Optional[Any]] = ContextVar("principal", default=None)
```

Modify `app/api/egress/audience.py` to add `resolve_principal(request: Any) -> Principal` and have `resolve_audience(request)` return `resolve_principal(request).audience`:
```python
import jwt
from app.core.governance.principal import Principal

JWT_SECRET_ENV = "ARGUS_JWT_SECRET"
_VALID_ROLES = {"junior", "senior", "admin"}


def resolve_principal(request: Any) -> Principal:
    """Resolve immutable Principal using JWT -> static admin token -> dev loopback -> anonymous (fail-closed)."""
    headers = getattr(request, "headers", None)
    jwt_secret = (os.getenv(JWT_SECRET_ENV) or "").strip()
    admin_secret = (os.getenv(ADMIN_TOKEN_ENV) or "").strip()

    if jwt_secret:
        token = _provided_credential(headers)
        if token:
            try:
                payload = jwt.decode(token, jwt_secret, algorithms=["HS256"])
                role = str(payload.get("role", "")).lower().strip()
                if role in _VALID_ROLES and payload.get("sub"):
                    aud = Audience.ADMIN if role == "admin" else Audience.END_USER
                    return Principal(
                        user_id=str(payload["sub"]),
                        role=role,
                        tenant_id=str(payload.get("tenant_id") or "default"),
                        audience=aud,
                        auth_source="jwt",
                    )
            except Exception as exc:
                logger.warning(f"🔒 [Auth] JWT verification failed: {exc!r}")
        return Principal(user_id="anonymous", role="junior", tenant_id="default", audience=Audience.END_USER, auth_source="anonymous")

    if admin_secret:
        provided = _provided_credential(headers)
        if provided and hmac.compare_digest(provided.encode("utf-8"), admin_secret.encode("utf-8")):
            return Principal(user_id="admin", role="admin", tenant_id="default", audience=Audience.ADMIN, auth_source="admin_token")
        return Principal(user_id="anonymous", role="junior", tenant_id="default", audience=Audience.END_USER, auth_source="anonymous")

    if is_direct_loopback(request):
        return Principal(user_id="loopback-dev", role="admin", tenant_id="default", audience=Audience.ADMIN, auth_source="loopback_dev")
    return Principal(user_id="anonymous", role="junior", tenant_id="default", audience=Audience.END_USER, auth_source="anonymous")


def resolve_audience(request: Any) -> Audience:
    return resolve_principal(request).audience
```

- [ ] **Step 4: Run test and egress regression**

Run: `pytest tests/unit/governance/test_principal_auth.py tests/unit/egress -o "addopts=" -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add app/core/governance/principal.py app/core/context/context.py app/api/egress/audience.py tests/unit/governance/test_principal_auth.py
git commit -m "feat(auth): add dual-track Principal resolution with JWT and loopback dev fallback"
```

---

### Task 3: `RouteGuard` 注入 `Principal` 上下文 + `policy.py` 从 YAML 同步 + 热重载接口

**Files:**
- Modify: `app/api/egress/policy.py:233-266`
- Modify: `app/api/egress/route_guard.py:25-35`
- Create: `app/api/routes/governance.py`
- Modify: `app/main.py` (mount `governance.router`)
- Test: `tests/unit/governance/test_policy_reload_api.py`

**Interfaces:**
- Consumes: `get_policy_engine()`, `resolve_principal(request)`, `principal_context`, `user_context`, `tenant_context`
- Produces: `sync_governance_egress_routes()`, `POST /api/governance/policy/reload`

- [ ] **Step 1: Write the failing test**

```python
# tests/unit/governance/test_policy_reload_api.py
from fastapi import FastAPI
from fastapi.testclient import TestClient
from app.api.egress.route_guard import register_plane_guard
from app.api.routes.governance import router as governance_router


def test_reload_requires_admin(monkeypatch):
    monkeypatch.setenv("ARGUS_ADMIN_TOKEN", "secret-admin")
    app = FastAPI()
    register_plane_guard(app)
    app.include_router(governance_router)
    client = TestClient(app)

    r_denied = client.post("/api/governance/policy/reload")
    assert r_denied.status_code == 403

    r_ok = client.post("/api/governance/policy/reload", headers={"X-Argus-Admin-Token": "secret-admin"})
    assert r_ok.status_code == 200
    assert r_ok.json()["ok"] is True
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/unit/governance/test_policy_reload_api.py -o "addopts=" -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'app.api.routes.governance'`

- [ ] **Step 3: Write minimal implementation**

In `app/api/egress/policy.py`, add `sync_governance_egress_routes()` called at module load and after reload:
```python
def sync_governance_egress_routes() -> None:
    """Sync user_plane / ops_plane routes from GovernancePolicy when available."""
    global USER_PLANE_ROUTES, OPS_PLANE_ROUTES, ROUTE_PLANE, _COMPILED_ROUTE_RULES
    try:
        from app.core.governance.policy_engine import get_governance_policy
        cfg = get_governance_policy().egress
    except Exception:
        return
    if cfg.user_plane_routes or cfg.ops_plane_routes:
        USER_PLANE_ROUTES = cfg.user_plane_routes
        OPS_PLANE_ROUTES = cfg.ops_plane_routes
        ROUTE_PLANE = tuple(
            [(m, p, USER_PLANE) for m, p in USER_PLANE_ROUTES]
            + [(m, p, OPS_PLANE) for m, p in OPS_PLANE_ROUTES]
        )
        _COMPILED_ROUTE_RULES = tuple((m, _template_pattern(p), pl) for m, p, pl in ROUTE_PLANE)
```

In `app/api/egress/route_guard.py`, bind `principal_context`, `user_context`, `tenant_context` in `try/finally` and check `principal.audience`.

Create `app/api/routes/governance.py`:
```python
from fastapi import APIRouter
from fastapi.responses import JSONResponse
from app.api.egress.policy import sync_governance_egress_routes
from app.core.governance.policy_engine import PolicyValidationError, get_policy_engine

router = APIRouter()


@router.post("/api/governance/policy/reload")
async def reload_governance_policy():
    try:
        policy = get_policy_engine().reload()
        sync_governance_egress_routes()
        return {"ok": True, "version": policy.version}
    except PolicyValidationError as exc:
        return JSONResponse(status_code=400, content={"ok": False, "error": str(exc)})
```

Mount `governance.router` in `app/main.py` alongside the other API routers.

- [ ] **Step 4: Run test and egress regression**

Run: `pytest tests/unit/governance/test_policy_reload_api.py tests/unit/egress -o "addopts=" -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add app/api/egress/policy.py app/api/egress/route_guard.py app/api/routes/governance.py app/main.py tests/unit/governance/test_policy_reload_api.py
git commit -m "feat(egress): sync route planes from GovernancePolicy and add admin reload endpoint"
```

---

### Task 4: `PermissionManager` 读写域与执行期二次校验

**Files:**
- Modify: `app/core/permission_manager.py:41-70`
- Test: `tests/unit/governance/test_permission_scopes.py`

**Interfaces:**
- Consumes: `principal_context`, `get_governance_policy().roles`
- Produces: `PermissionManager.is_scope_allowed(scope: str, mode: str = "read") -> bool`, `PermissionManager.assert_tool_allowed(tool_name: str) -> None`

- [ ] **Step 1: Write the failing test**

```python
# tests/unit/governance/test_permission_scopes.py
import pytest
from app.api.egress.contracts import Audience
from app.core.context.context import principal_context
from app.core.governance.principal import Principal
from app.core.permission_manager import PermissionManager, PermissionDeniedError


def test_role_scope_and_tool_enforcement():
    pm = PermissionManager()
    token = principal_context.set(Principal("u1", "junior", "t1", Audience.END_USER, "jwt"))
    try:
        assert pm.is_scope_allowed("schema", mode="read") is True
        assert pm.is_scope_allowed("prompt_versions", mode="write") is False
        assert pm.is_tool_allowed("u1", "execute_audit_sql") is False
        with pytest.raises(PermissionDeniedError):
            pm.assert_tool_allowed("execute_audit_sql")
    finally:
        principal_context.reset(token)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/unit/governance/test_permission_scopes.py -o "addopts=" -v`
Expected: FAIL with `ImportError: cannot import name 'PermissionDeniedError'`

- [ ] **Step 3: Write minimal implementation**

Update `app/core/permission_manager.py` to read `principal_context.get()`, look up `get_governance_policy().roles[role]`, implement `is_scope_allowed` and `assert_tool_allowed` (raising `PermissionDeniedError`), and preserve `get_user_role(user_id)` as fallback only when `principal_context` is `None`.

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/unit/governance/test_permission_scopes.py -o "addopts=" -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add app/core/permission_manager.py tests/unit/governance/test_permission_scopes.py
git commit -m "feat(permissions): enforce read/write scopes and runtime tool guard via Principal"
```

---

### Task 5: `SQLASTSecurityAuditor` 与 Legal `case_isolation` 策略对齐

**Files:**
- Modify: `domains/hsa/skills/sql/sql_ast_security_auditor.py:83-165`
- Modify: `domains/legal/security/case_isolation.py:50-75`
- Test: `tests/unit/governance/test_sql_and_case_policy_alignment.py`

**Interfaces:**
- Consumes: `get_governance_policy().sql`, `principal_context`

- [ ] **Step 1: Write the failing test**

```python
# tests/unit/governance/test_sql_and_case_policy_alignment.py
import pytest
from app.skills.security import SecurityViolationError
from domains.hsa.skills.sql.sql_ast_security_auditor import SQLASTSecurityAuditor


def test_forbidden_ddl_remains_hard_blocked():
    expr = SQLASTSecurityAuditor.parse_ast("DROP TABLE dwd_settlement")
    with pytest.raises(SecurityViolationError):
        SQLASTSecurityAuditor.audit_disallowed_nodes(expr)
```

- [ ] **Step 2: Run test to verify it fails / passes baseline**

Run: `pytest tests/unit/governance/test_sql_and_case_policy_alignment.py -o "addopts=" -v`

- [ ] **Step 3: Write minimal implementation**

In `domains/hsa/skills/sql/sql_ast_security_auditor.py`, extend `audit_table_whitelist` to honor non-empty `get_governance_policy().sql.allowed_tables` alongside `schema_registry`, and keep `FORBIDDEN_NODES` hardcoded. In `domains/legal/security/case_isolation.py`, default `tenant_id` / `user_id` from `principal_context.get()` when omitted.

- [ ] **Step 4: Run full offline governance + egress suite**

Run: `pytest tests/unit/governance tests/unit/egress -o "addopts=" -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add domains/hsa/skills/sql/sql_ast_security_auditor.py domains/legal/security/case_isolation.py tests/unit/governance/test_sql_and_case_policy_alignment.py
git commit -m "feat(governance): align SQL whitelist and legal case isolation with GovernancePolicy"
```
