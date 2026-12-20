# 生产级路由可靠性设计（Copilot Fusion 对齐）

日期：2026-12-20
分支：`refactor/generic-base-domain-decoupling`

## 1. 目标与边界

对照 **Copilot Fusion：为生产环境而构建** 四大支柱，将 Argus-Agent 的模型路由升级为「单一 YAML 事实源 + 启动校验 + 健康感知/RBAC/能力成本排序 + 可观察回退指标」：

1. **策略即数据**：将 `configs/endpoint_pools.json`、`configs/role_configs.json` 与 `ComplexityClassifier` 的硬编码规则全部合并至单一文件 `configs/routing_policy.yaml`，启动与重载时按 Pydantic v2 模型严格校验，并接入 `ArtifactVersionRegistry`（`artifact_type="routing_policy"`）支持 SHA-256 校验快照与回滚。
2. **健康感知型方案**：`EndpointPoolManager.select_best_endpoint()` / `ModelPoolRouter` 过滤禁用节点、管理员白名单、用户角色 RBAC `allowed_models`、冷却/熔断节点、缺失凭据节点及配额/限流节点；按 `health_weight * stability + capability_weight * cap_match + cost_weight * cost_score` 对健康候选节点综合排序，并标记命中的 `rule_id`。
3. **管理员控制**：`routing_policy.yaml` 的 `admin_allowlist` 与 `governance_policy.yaml` 的 `roles.*.allowed_models` 共同约束可用模型集合；空 `admin_allowlist` 默认允许池中 `weight > 0` 的端点，显式配置后立即收紧为白名单。
4. **可观察的回退机制**：所有跳过节点（`cooling`、`rate_limit`、`quota`、`missing_key`、`disabled`、`admin_allowlist_denied`、`rbac_denied`、`unhealthy`）与回退事件（`pool_exhausted`、`cooldown`、`endpoint_unavailable`）均结构化记录与计数：
   - 在现有 `GET /api/usage/stats` 返回中新增 `routing_observability`（零新增 HTTP 路由，不扩 `OPS_PLANE`）。
   - 在评测框架 `CaseEvalMetrics` / `EvalAggregateMetrics` / `EvalGateThresholds` 中新增 `routing_skip_count`、`routing_fallback_count` 与可选门禁阈值 `max_routing_fallback_count`。

## 2. 单一事实源结构：`configs/routing_policy.yaml`

```yaml
version: "1.0"
admin_allowlist: [] # 为空表示默认允许 weight > 0 的启用端点；非空则严格白名单

model_capabilities:
  ppio-premium: [tools, reasoning, long_context]
  ppio-lightweight: [tools, fast]
  ppio-mimo: [tools, reasoning]

complexity_rules:
  - rule_id: "complexity.high.signals"
    tier: "HIGH"
    keywords: ["团伙", "欺诈环", "共用", "联邦", "图谱", "多层关联", "跨机构", "跨年", "环路", "图分析", "graph", "fraud_ring"]
    case_insensitive_keywords: ["fraud_ring", "graph", "联邦"]
  - rule_id: "complexity.high.length"
    tier: "HIGH"
    min_length: 201
  - rule_id: "complexity.low.signals"
    tier: "LOW"
    keywords: ["性别冲突", "重复收费", "查一下", "列出", "显示", "总数", "数量", "多少"]
    max_length: 49
  - rule_id: "complexity.medium.default"
    tier: "MEDIUM"

routing_rules:
  - rule_id: "role.planner_heavy.high"
    role: "planner_heavy"
    complexity: "HIGH"
    pool: "tier-1-chat"
    preferred_endpoint: "ppio-premium"
    required_capabilities: [tools, reasoning]
    health_weight: 0.5
    capability_weight: 0.35
    cost_weight: 0.15
  # ... 其余角色与 default 兜底规则

roles:
  # 原 configs/role_configs.json 完整迁移至此

pools:
  # 原 configs/endpoint_pools.json 完整迁移至此
```

## 3. 核心模块与不变式

1. **`app/infra/routing_policy.py`**：
   - `RoutingPolicy`、`PoolSpec`、`EndpointSpec`、`RoleRouteSpec`、`ComplexityRule`、`RoutingRule`、`RoutingDecision` 均为 frozen Pydantic v2 模型。
   - 校验不变式：
     - `complexity_rules` 与 `routing_rules` 的 `rule_id` 全局唯一；
     - `roles.*.pool`、`routing_rules.*.pool`、`pools.*.fallback_pool` 必须存在于 `pools`；
     - `preferred_endpoint` 非空时必须存在于 `pools` 的某个端点中；
     - `admin_allowlist` 非空时，项可为端点 `id` 或 `model_name`；
     - 权重字段非负；重载失败抛出 `RoutingPolicyValidationError` 并保留旧策略（fail-closed）。
2. **`app/infra/complexity_classifier.py`**：
   - 保留 `classify(text)` 类方法签名，新增 `classify_with_rule(text) -> tuple[str, str]`，委派给 `get_routing_policy()`。
3. **`app/core/governance/artifact_versions.py`**：
   - `VALID_ARTIFACT_TYPES` 加入 `"routing_policy"`，支持 `snapshot()` 与 `rollback_to_version()`（SHA-256 校验）。
4. **`app/core/governance/policy_engine.py`**：
   - `RolePolicy` 新增可选字段 `allowed_models: FrozenSet[str] = Field(default_factory=lambda: frozenset({"*"}))`，向后兼容现有 `governance_policy.yaml`。
5. **`app/infra/endpoint_pool_manager.py` & `app/infra/model_pool_router.py`**：
   - 默认配置路径改为 `configs/routing_policy.yaml`（保留旧 JSON 路径回退参数以便单测注入）。
   - `rank_candidates()` 按过滤原因记录跳过事件并综合排序。
   - `ModelPoolRouter` 记录 `rule_id`、跳过原因与回退原因，保留原有 `(llm, model_id)` 返回契约。
6. **`app/infra/usage_tracker.py`**：
   - 默认从 `configs/routing_policy.yaml` 加载模型配置与角色配置。
   - 新增线程安全的 `record_routing_skip`、`record_routing_fallback`、`record_rule_hit` 与 `get_routing_observability_snapshot()`，随 `today` 切换自动清零。
   - `get_governance_snapshot()` 附加 `routing_observability` 字段。
7. **`app/core/evaluation/`**：
   - `EvalTelemetryScope` 新增 `routing_skip_count`、`routing_fallback_count`、`routing_skips_by_reason`、`routing_fallbacks_by_reason`、`rule_hits`。
   - `CaseEvalMetrics` 新增 `routing_skip_count`、`routing_fallback_count`。
   - `EvalAggregateMetrics` 新增 `total_routing_skips`、`total_routing_fallbacks`、`avg_routing_fallbacks_per_case`。
   - `EvalGateThresholds` 新增 `max_routing_fallback_count: Optional[int] = Field(default=None, ge=0)`。
   - `aggregate_metrics()` 与 `evaluate_gates()` 汇总并校验上述指标。

## 4. 旧文件处置

- 完整迁移 `configs/endpoint_pools.json` 与 `configs/role_configs.json` 内容至 `configs/routing_policy.yaml` 后，删除冗余双源避免漂移；如需兼容外部脚本传参，构造函数仍支持按扩展名（`.yaml`/`.yml` 或 `.json`）加载。
