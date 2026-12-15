# 子系统 3：全域全量审计与回放归档设计规约

- **日期**：2026-12-15
- **状态**：待用户确认
- **前置依赖**：子系统 1（`configs/governance_policy.yaml` 与 `Principal` 上下文）
- **所属范围**：Argus-Agent 安全与治理四件套改造 — 子系统 3（全量审计）

---

## 1. 背景与目标

当前项目的审计能力存在域割裂与缺少生命周期治理的问题：
1. `domains/legal/security/audit_trail.py` 已实现基于 SQLite + SHA-256 哈希链的防篡改账本（`LegalAuditTrail`），但仅限 Legal 域使用。
2. HSA 域的 SQL 执行、工具调用、人工关卡决策及运维写操作尚未统一纳入防篡改审计账本，缺少统一的结果指针（`run_id` / `checkpoint_id` / `sql_hash`）与只读回放接口。
3. 缺少基于 `retention_days` 的过期审计数据归档与不破链清理机制。

**本子系统目标**：
- 抽离并升级为全域 SQLite SHA-256 哈希链审计账本（`app/core/governance/audit_trail.py`），统一覆盖 HSA、Legal、HumanGate 与高危 API。
- 记录脱敏后的输入摘要、工具/SQL 参数与结果指针，提供管理员只读回放（不重跑 LLM/SQL）与链完整性校验接口。
- 支持按 `audit.retention_days`（默认 180 天）进行“锚点归档法”清理，清理后剩余链路仍可通过 `verify_chain()`。

---

## 2. 策略声明与统一账本模型

### 2.1 `configs/governance_policy.yaml` 扩展

```yaml
audit:
  enabled: true
  retention_days: 180
  archive_dir: "data/history/audit_archive"
  summary_max_chars: 500
  capture_events:
    - "auth_deny"
    - "permission_deny"
    - "sql_exec"
    - "tool_call"
    - "human_gate"
    - "api_write"
```

### 2.2 `AuditEntry` 数据模型（`app/core/governance/audit_trail.py`）

- **主体上下文**：`seq`、`timestamp`、`domain`（`hsa` / `legal` / `ops`）、`tenant_id`、`user_id`、`session_id`。
- **事件要素**：`event_type`、`action`、`status`（`OK` / `DENIED` / `ERROR` / `TIMEOUT`）。
- **脱敏载荷**：`input_summary`（经 `PIISanitizer.sanitize` 脱敏并截断）、`params_sanitized`（脱敏参数 JSON）、`pii_redacted_count`。
- **结果指针**：`result_pointer`（JSON：`run_id`、`checkpoint_id`、`sql_hash`、`artifact_ref`）。
- **防篡改链**：`prev_hash`、`entry_hash`（SHA-256 串联以上全部字段）。

`domains/legal/security/audit_trail.py` 保留 `LegalAuditTrail` 门面与既有方法签名，底层复用统一内核以保证既有 Legal 单测兼容。

---

## 3. 全链路埋点、异步防断链与只读回放

### 3.1 关键埋点接入
- **鉴权与权限拦截**：`RouteGuard` 拒绝 401/403、`PermissionManager` 工具/读写域越权拦截时记录 `auth_deny` / `permission_deny`。
- **SQL 执行**：`HSASQLSecurityGateway` 记录 `sql_exec`（脱敏 SQL 摘要、`sql_hash`、耗时与行数指针，不落盘明细数据行）。
- **工具调用**：关键工具与 `StructuredTracer` 结束节点记录 `tool_call`（脱敏入参 + 结果摘要 + `run_id`）。
- **人工关卡与写接口**：`HumanGate` 签发确认令牌、确认消费、图内挂起/放行/拒绝/超时记录 `human_gate` 与 `api_write`。

### 3.2 异步防断链写入器
- 主流程调用 `audit_trail.record(...)` 仅向有界内存队列投递，不阻塞 SSE 主推流。
- 后台单写线程按 FIFO 串行计算 `prev_hash -> entry_hash` 并批量写入 SQLite（WAL 模式）；应用关闭时执行 `flush()` 刷盘剩余事件。
- 若队列满且为高危安全事件（`auth_deny` / `human_gate` / `api_write`），降级为短超时同步写入并打 `CRITICAL` 告警，不静默丢弃。

### 3.3 管理员只读回放与验链接口（登记为 `OPS_PLANE`）
- `GET /api/audit/replay?session_id=...&limit=100`：按 `seq` 升序返回脱敏后的时间线与结果指针，零副作用，不重跑 LLM 或数据库。
- `GET /api/audit/verify`：执行 `verify_chain()` 校验链完整性，返回 `valid`、`total_entries` 与首个破链位置 `broken_at_seq`。

---

## 4. 180 天留存归档清理（锚点归档法）

为避免直接 `DELETE` 过期行导致剩余首条记录失去前驱而破链，清理流程采用「锚点归档法」：
1. 扫描 `timestamp < now - retention_days` 的连续前缀记录。
2. 导出为 `audit_archive_YYYYMMDD_<start_seq>_<end_seq>.jsonl`，末尾附带该段末条记录的 `entry_hash`。
3. 在 SQLite 元数据表更新**创世锚点（Genesis Anchor）**为 `(end_seq, entry_hash)`，再原子删除已归档行。
4. `verify_chain()` 从当前锚点开始逐条验证后续记录，确保归档清理后链校验仍为 `valid=True`。

---

## 5. 离线单测（`tests/unit/governance/`）

- `test_audit_trail_core.py`：PII 脱敏入账、异步批量写入后 `verify_chain()` 通过、篡改任意字段精确识别 `broken_at_seq`。
- `test_audit_retention.py`：模拟超期记录归档导出 + 锚点更新 + 删除后，剩余链路 `verify_chain()` 仍通过。
- `test_audit_replay_api.py`：非管理员访问 `/api/audit/replay` 返回 403；管理员按 `session_id` 只读回放返回完整时间线与结果指针。
