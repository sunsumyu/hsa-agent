# 子系统 4：分通道滑动窗熔断与产物版本化回滚设计规约

- **日期**：2026-12-15
- **状态**：待用户确认
- **前置依赖**：子系统 1（`configs/governance_policy.yaml`）、子系统 2（`HumanGate`）、子系统 3（`AuditTrail`）
- **所属范围**：Argus-Agent 安全与治理四件套改造 — 子系统 4（熔断与回滚）

---

## 1. 背景与目标

当前项目的稳定性与回退能力集中在单次请求与单点模型层面：
1. `app/core/guardrails/run_budget_guard.py` 负责单次运行的 Token / USD / 步数硬上限；`app/api/stream_circuit_breaker.py` 负责单模型 403/余额耗尽拉黑。
2. 缺少跨请求的**滑动时间窗异常率熔断**（例如 5 分钟内系统故障率 > 20% 时自动隔离故障依赖）。
3. 除 Prompt 版本回滚外，`governance_policy.yaml` 与经验记忆库（`admission_guard`）缺少统一的版本快照与受控回滚能力。

**本子系统目标**：
- 建立分通道三态滑动时间窗熔断器（`SlidingWindowCircuitBreaker`），对 `llm`、`clickhouse_sql`、`external_tool` 独立熔断与半开探活自愈。
- 建立统一产物版本注册表（`ArtifactVersionRegistry`），覆盖 `governance_policy`、`prompt`、`experience_memory` 三类核心产物，回滚操作受 `HumanGate` 保护并记入 `AuditTrail`。

---

## 2. 策略声明与三态滑动窗熔断器

### 2.1 `configs/governance_policy.yaml` 扩展

```yaml
circuit_breaker:
  enabled: true
  window_min: 5
  error_rate: 0.2
  min_samples: 10
  cooldown_seconds: 60
  half_open_max_probes: 2
  channels:
    llm: {}
    clickhouse_sql: {}
    external_tool: {}

artifact_versioning:
  max_versions_per_artifact: 30
  snapshot_dir: "data/history/artifact_snapshots"
```

### 2.2 `SlidingWindowCircuitBreaker`（`app/core/governance/circuit_breaker.py`）

- **通道隔离**：`llm`、`clickhouse_sql`、`external_tool` 各自独立统计与熔断，避免单一外部依赖抖动拖垮全站服务。
- **环形时间桶**：按 10 秒粒度统计 `window_min` 内的总请求数与系统级失败数（仅计入超时、连接失败、5xx、模型池枯竭等基础设施异常；业务“零发现”及 AST/权限预期拦截不计入故障率）。
- **三态流转**：
  - `CLOSED`：当 `total >= min_samples` 且 `failures / total > error_rate` 时切换为 `OPEN`，记录审计事件并告警。
  - `OPEN`：直接拒绝该通道请求并抛出 `ChannelCircuitOpenError`；经过 `cooldown_seconds` 后自动进入 `HALF_OPEN`。
  - `HALF_OPEN`：仅放行 `half_open_max_probes` 次探测；全部成功则恢复 `CLOSED`，任意失败立即回到 `OPEN` 并重置冷却时间。
- **运维复位**：新增 `POST /api/governance/circuit-breaker/reset`（`OPS_PLANE`），支持管理员手动复位或强制熔断。

---

## 3. 统一产物版本化与回滚（`ArtifactVersionRegistry`）

### 3.1 版本元数据模型（`app/core/governance/artifact_versions.py`）
- 字段：`artifact_type`（`governance_policy` | `prompt` | `experience_memory`）、`artifact_id`、`version_id`、`sha256`、`created_by`、`created_at`、`parent_version_id`、`reason`、`snapshot_path`。
- 保留上限按 `max_versions_per_artifact`（默认 30 版）滚动清理旧快照。

### 3.2 三类产物接入
1. **`governance_policy`**：每次通过 `/api/governance/policy/reload` 生效新配置时自动生成不可变快照；回滚时先经 `GovernancePolicy` Pydantic 校验，再原子替换内存快照与配置文件。
2. **`prompt`**：兼容现有 `prompt_version_manager` 与 `/api/prompts/rollback`，在 `ArtifactVersionRegistry` 中同步登记索引与 `sha256`。
3. **`experience_memory`**：在 `admission_guard` 写入经验样本时记录批次快照（含新增样本 ID 与被覆盖旧值），支持按批次一键回滚消除投毒样本。

### 3.3 运维接口（`OPS_PLANE`）
- `GET /api/governance/artifacts/{artifact_type}/{artifact_id}/versions`：查询版本历史。
- `POST /api/governance/artifacts/rollback`：强制挂载子系统 2 `require_human_confirm` 两步确认，校验 `sha256` 后执行回滚并写入子系统 3 `AuditTrail`。

---

## 4. 现有模块联动与错误处理

- **`StreamCircuitBreaker`**：保留单模型 403/余额耗尽拉黑；当整条降级链耗尽导致通道错误率超阈值时，由 `llm` 通道熔断器接管全局限流，并通过 `EgressGate` 返回脱敏提示。
- **`RunBudgetTracker`**：继续负责单次运行的 Token/成本/步数硬上限，与跨请求滑动窗熔断正交配合。
- **`HSASQLSecurityGateway`**：接入 `clickhouse_sql` 通道熔断，明确排除 `SecurityViolationError` 等预期安全拦截。
- **错误语义**：`OPEN` 拒绝统一映射 `503 Service Unavailable`（流式走 `EgressGate` 脱敏提示）；快照缺失或 `sha256` 校验失败返回 `409 Conflict` 并保持现状不变。

---

## 5. 离线单测（`tests/unit/governance/`）

- `test_circuit_breaker.py`：最小样本保护、超阈值开路、冷却后半开、探活成功恢复、探活失败重开、通道隔离、安全拦截不计入故障率。
- `test_artifact_versions.py`：`governance_policy` 与 `experience_memory` 快照与回滚、`sha256` 篡改拦截、需 `HumanGate` 确认及写入 `AuditTrail`。
