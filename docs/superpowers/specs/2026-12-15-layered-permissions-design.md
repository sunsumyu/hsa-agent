# 子系统 1：分层权限与统一策略引擎设计规约

- **日期**：2026-12-15
- **状态**：待用户确认
- **所属范围**：Argus-Agent 安全与治理四件套改造 — 子系统 1（分层权限）

---

## 1. 背景与目标

当前 Argus-Agent 的权限与隔离机制分散在多个模块中：
1. `app/core/permission_manager.py` 的 `get_user_role` 通过 `user_id` 子串（`"admin"` / `"jr"`）做模拟映射，默认回落为 `SENIOR`，且仅在工具列表加载阶段过滤，缺少执行期二次校验与读写域区分。
2. `app/api/egress/audience.py` 与 `app/api/egress/policy.py` 使用 `ARGUS_ADMIN_TOKEN` / 本机回环与 Python 常量表管理受众和路由分面。
3. `domains/hsa/skills/sql/sql_ast_security_auditor.py` 的表白名单与 `domains/legal/security/case_isolation.py` 的案件伦理墙各自维护，未与统一身份上下文打通。

**本子系统目标**：
- 将角色工具权限、读写作用域（`read_scope` / `write_scope`）、SQL 表白名单及 `EgressGate` 路由分面全部收口至单一声明式 YAML 策略文件（`configs/governance_policy.yaml`），并支持启动强校验与管理员原子热重载。
- 建立「生产 JWT 验签 + 静态管理员令牌兼容 + 本地开发回环免密」的渐进式双轨身份解析，注入 `Principal` 上下文并打通全链路门禁。
- 严格遵循 `AGENTS.md` 死门禁：**Fail-Closed（默认拒绝）**、**出口单一通道**、**SQL AST 不可绕过物理拦截**。

---

## 2. 架构与核心组件

```text
HTTP Request
  │
  ▼
[PrincipalMiddleware / audience.py]
  ├─ 1. JWT 验签 (ARGUS_JWT_SECRET) ──▶ Principal(user_id, role, tenant_id, audience)
  ├─ 2. 静态令牌 (ARGUS_ADMIN_TOKEN) ──▶ Principal(role=ADMIN, audience=ADMIN)
  └─ 3. 本机直连回环 (仅开发无密钥模式) ─▶ Principal(role=ADMIN, auth_source="loopback_dev")
  │  (注入 ContextVar: user_context, tenant_context, principal_context)
  ▼
[RouteGuard (app/api/egress/route_guard.py)]
  └─ 读取 GovernancePolicy.egress 路由分面 ──▶ 非 ADMIN 访问 OPS_PLANE 返回 403
  │
  ▼
[业务路由 / LangGraph 执行]
  ├─ PermissionManager ──▶ 从 GovernancePolicy.roles 校验 allowed_tools + read_scope/write_scope
  ├─ SQLASTSecurityAuditor ──▶ 从 GovernancePolicy.sql 读取 allowed_tables + 注入 tenant_id；代码硬锁 FORBIDDEN_NODES
  ├─ Legal case_isolation ──▶ 直接消费 principal_context.tenant_id / user_id
  └─ EgressGate ──▶ 按 principal.audience 放行 ContentClass 并做整文门禁
```

### 2.1 统一策略文件与引擎

- **配置文件路径**：`configs/governance_policy.yaml`
- **策略引擎模块**：`app/core/governance/policy_engine.py`

策略结构（Pydantic v2 `frozen=True` 模型 `GovernancePolicy`）：

```yaml
version: "1.0"
auth:
  jwt_algorithm: "HS256"
  require_jwt: false                # 为 true 时，非静态令牌且非开发回环请求在用户面也返回 401
  allow_loopback_dev: true          # 仅当 ARGUS_JWT_SECRET 与 ARGUS_ADMIN_TOKEN 均未配置时生效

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
  allowed_tables: []                # 由现有 schema_registry / SQLASTSecurityAuditor 表白名单迁入
  enforce_tenant_isolation: true    # 是否强制注入 tenant_id 过滤条件

egress:
  user_plane_routes:                # 接管 app/api/egress/policy.py USER_PLANE_ROUTES
    - ["POST", "/agent/chat"]
    - ["GET", "/agent/sessions"]
  ops_plane_routes:                 # 接管 app/api/egress/policy.py OPS_PLANE_ROUTES
    - ["POST", "/api/prompts/rollback"]
    - ["POST", "/api/governance/policy/reload"]
```

**加载与热重载机制**：
1. 应用启动阶段加载 `configs/governance_policy.yaml`，通过 Pydantic v2 校验字段完整性及路由唯一性（同一 `(METHOD, PATH)` 不可同时出现在 `user_plane_routes` 与 `ops_plane_routes`）。校验失败直接抛出异常阻断启动。
2. 管理员可通过 `POST /api/governance/policy/reload`（登记为 `OPS_PLANE`）触发热重载：先解析并构造完整新 `GovernancePolicy` 实例，校验通过后再原子替换内存引用；校验失败则返回 HTTP `400` 校验错误并继续沿用旧快照。

### 2.2 统一身份主体与双轨鉴权

- **主体模块**：`app/core/governance/principal.py`
- **受众入口**：扩展 `app/api/egress/audience.py`

```python
@dataclass(frozen=True)
class Principal:
    user_id: str
    role: AuditRole
    tenant_id: str
    audience: Audience
    auth_source: Literal["jwt", "admin_token", "loopback_dev", "anonymous"]
```

**解析优先级（Fail-Closed）**：
1. **JWT 模式（配置了 `ARGUS_JWT_SECRET` 或公钥时）**：校验 `Authorization: Bearer <token>` 签名与 `exp`，读取 `sub`（`user_id`）、`role`（映射为 `AuditRole`，未知角色直接拒绝）与 `tenant_id`。验签失败或过期不降级，直接视为未认证。
2. **静态管理员令牌（配置了 `ARGUS_ADMIN_TOKEN` 时）**：以 `hmac.compare_digest` 校验 `Bearer` 或 `X-Argus-Admin-Token`，匹配则授予 `Principal(user_id="admin", role=AuditRole.ADMIN, tenant_id="default", audience=Audience.ADMIN, auth_source="admin_token")`。
3. **本机回环开发模式**：仅当 `ARGUS_JWT_SECRET` 与 `ARGUS_ADMIN_TOKEN` **均未配置**、`policy.auth.allow_loopback_dev` 为 `True` 且 `is_direct_loopback(request)` 为 `True`（无代理转发头）时，授予开发态 `ADMIN`。
4. **默认兜底**：其余情况均不得授予 `ADMIN`；若 `require_jwt=True` 返回 401，否则构造 `auth_source="anonymous"`（最低受限权限，`audience=END_USER`）。绝不读取 `X-User-Role` 等客户端自报身份头。

解析出的 `Principal` 在 FastAPI 中间件中写入 `ContextVar`（同步更新 `user_context`、`tenant_context` 及新增 `principal_context`），并在响应结束后 `reset`。

---

## 3. 现有模块适配清单

| 模块 | 改造内容 | 保留不变式 |
| :--- | :--- | :--- |
| `app/core/permission_manager.py` | 优先从 `principal_context` 获取角色；新增 `is_scope_allowed(scope, mode)`；在工具执行统一入口二次校验 `is_tool_allowed` | 保留 `permission_manager` 单例与原方法签名兼容 |
| `app/api/egress/policy.py` | 作为出口策略唯一事实源门面，从 `GovernancePolicy.egress` 读取路由分面并暴露给 `route_guard.py` | 未登记路由默认按 `OPS_PLANE` 拒绝；`EVENT_ALLOWED_CLASSES` 与 `EGRESS_POLICY` 保持不可越权 |
| `domains/hsa/skills/sql/sql_ast_security_auditor.py` | `audit_table_whitelist` 读取 `GovernancePolicy.sql.allowed_tables`；按 `enforce_tenant_isolation` 注入租户过滤 | `FORBIDDEN_NODES`（DDL/DML）与堆叠分号物理拦截仍在代码层硬编码锁死 |
| `domains/legal/security/case_isolation.py` | `verify_case_access` 优先消费 `principal_context.tenant_id` 与 `user_id` | 保留原有 `LegalEthicalWallError` 403 拦截语义 |

---

## 4. 错误处理与安全边界

1. **配置异常**：YAML 语法错误、缺失必填段、未知角色或路由分面冲突时，启动即失败（`ValueError`）；运行期重载失败返回 `400` 且保留原策略快照，不出现部分生效或空权限表。
2. **鉴权失败**：JWT 过期/签名无效访问 `OPS_PLANE` 一律返回 `403`；开启 `require_jwt` 时访问 `USER_PLANE` 返回 `401`。
3. **工具与读写越权**：执行期拦截未授权工具或 `write_scope` 越权操作，抛出 `SecurityViolationError` 并记录结构化安全日志。

---

## 5. 验证策略（零 LLM 离线测试）

1. **既有守卫回归**：执行 `pytest tests/unit/egress -o "addopts="`，验证路由分面、受众判定、内容分级与泄露库回归全通过。
2. **新增单测套件（`tests/unit/governance/`）**：
   - `test_policy_engine.py`：YAML 合法加载、重复路由/缺失字段阻断、原子热重载失败回滚旧快照。
   - `test_principal_auth.py`：JWT 合法/过期/篡改/未知角色、静态 `ARGUS_ADMIN_TOKEN`、本机回环与伪造 `X-Forwarded-For` 拦截。
   - `test_permission_scopes.py`：`read_scope` / `write_scope` 拦截与工具执行期二次校验。
3. **静态质量检查**：执行 `python scripts/code_quality_audit.py` 确保无新增超长文件或静默异常。
