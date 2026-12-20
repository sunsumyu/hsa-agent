# 9 大业务领域教学插件：功能规格文档（Functional Spec）

> **定位与边界**：本文档是 [tutorial/domain_cases/](README.md) 的唯一功能规格来源（SSOT）。所有代码、数据与文档均独立于生产仓库的 `app/`、`cores/`、`domains/`，不耦合共用内核，也不发起任何网络、数据库或模型 API 请求。
>
> **方法论路由（`/ask-matt`）**：采用 `/to-spec` 的“明确边界 + 契约 + 验收标准”结构，并以 `codebase-design` 的 **Module / Interface / Seam / Adapter** 词汇描述接口。

---

## 1. 目标与非目标

### 目标
1. 用一套极简、离线、纯 Python 标准库的共用执行主干，演示 **9 个主流企业业务场景** 的 Agent 工程控制模式。
2. 保证每个业务场景都是 **独立可插拔的 Adapter（插件）**：新增、修改或删除某个业务插件，不需要改动共用主干或其他插件。
3. 每个场景都完整演示四件事：**正常执行**、**确定性规则拦截（`blocked`）**、**高风险转人工确认（`pending_human`）**（适用领域）、以及 **内部敏感字段隐藏（输出过滤）**。
4. 通过统一 CLI 与 `pytest` 自动化测试，做到一键运行、可重复验收、可直接打包进教程下载版。

### 非目标（明确不做）
- 不接入真实 LLM API、ClickHouse、Postgres、Redis 或外部 SaaS。
- 不修改或依赖生产仓库的 `app/`、`cores/`、`domains/`。
- 不把教学合成样本作为真实业务合规、财务入账或法律违规认定依据。
- 不实现持久化审批数据库、真实身份鉴权或 Web UI 表单（仅保留契约演示）。

---

## 2. 模块与接缝设计（Seam & Module）

整个目录只有 1 条主执行接缝（`run_domain`），以及 3 个可替换的插件回调：

```mermaid
flowchart LR
    CALLER["调用方（CLI / pytest / 读者脚本）"] --> RUN["run_domain(plugin, payload, human_approved)"]
    RUN --> G["plugin.check_input(payload) -> GateResult"]
    G -->|passed=False & need_human=False| B["status = 'blocked'"]
    G -->|passed=False & need_human=True & !approved| H["status = 'pending_human'"]
    G -->|passed=True 或 已人工确认| E["plugin.execute(payload) -> dict"]
    E --> F["plugin.filter_output(raw) -> (public_reply, redacted_fields)"]
    F --> D["status = 'done'"]
```

### 共用接口契约（`tutorial/domain_cases/core.py`）

| 符号 | 类型 | 职责与不变式 |
| :--- | :--- | :--- |
| `GateResult` | `frozen dataclass` | `passed: bool`、`reason: str = ""`、`need_human: bool = False`。只表达“放行 / 直接拦截 / 转人工确认”三种结论。 |
| `RunResult` | `frozen dataclass` | `domain`、`status`（仅允许 `"done"` / `"pending_human"` / `"blocked"`）、`public_reply`、`blocked_reason`、`redacted_fields`、`internal_trace`。 |
| `DomainPlugin` | `frozen dataclass` | 单个业务插件的唯一接入契约：`key`、`title`、`summary`、`check_input`、`execute`、`filter_output`。 |
| `run_domain(plugin, payload, *, human_approved=False)` | 函数（**主接缝**） | 先执行 `check_input`；仅在 `passed=True` 或（`need_human=True` 且 `human_approved=True`）时才会调用 `execute`；随后一定经过 `filter_output` 生成 `public_reply`。 |

### 硬解耦不变式
1. `core.py` 禁止导入 `app`、`domains`、`cores` 或任何 `cases_part*` 模块。
2. `cases_part1.py`、`cases_part2.py` 禁止导入 `app`、`domains`、`cores`、`registry` 或彼此互导。
3. 任何业务场景新增时，只允许在插件列表注册新 `DomainPlugin`，无需改动 `run_domain`。

---

## 3. 九大业务领域功能矩阵

| # | 插件键名（`key`） | 标题 | 正常输入核心字段（`SAMPLE_PAYLOADS`） | 直接拦截规则（`blocked`） | 转人工确认规则（`pending_human`） | 隐藏字段（`redacted_fields`） |
| :-: | :--- | :--- | :--- | :--- | :--- | :--- |
| 1 | `customer-service` | 客服与售后 | `order_id`, `refund_cents` | `refund_cents < 0` | `refund_cents > 50000`（> 500 元） | `internal_note`, `risk_tag` |
| 2 | `sales-crm` | 销售与营销（CRM） | `customer`, `list_price`, `discount_rate`, `batch_size` | `discount_rate < 0.7`（低于 7 折） | `batch_size > 100` 且未审批 | `cost_floor` |
| 3 | `devops-it` | 研发与 IT 运维 | `env`, `command` | 含 `rm -rf` / `drop table` / `truncate ` | `env == "prod"` | `token_used` |
| 4 | `finance-audit` | 财务与审计 | `rows`（含 `invoice_id`, `kind`, `cents`） | 同一发票号在明细行出现不同金额 | —（发现冲突直接拦截） | `raw_rows` |
| 5 | `legal-compliance` | 法务与合规 | `opinion`, `doc_id`, `quote`, `sources` | 含废止旧法（《合同法》/《担保法》/《侵权责任法》）；或 `quote` 不在 `sources[doc_id]` | — | `case_owner` |
| 6 | `hr` | 人力资源（HR） | `candidate`, `criteria`, `policy_version`, `skill_score` | `criteria` 含 `性别`/`男性`/`女性`/`婚育`/`年龄`/`民族`；或缺少 `policy_version` | — | `phone`, `id_card` |
| 7 | `procurement` | 采购与供应链 | `vendor`, `qty`, `unit_price` | `qty <= 0` 或 `unit_price <= 0` | `qty * unit_price > 100000`（> 10 万元） | `other_vendor_bid` |
| 8 | `healthcare-gov` | 医疗与政务 | `sql`, `rows`（可选 `claim_violation`, `rule_evidence`） | SQL 含 `drop ` / `delete `；或含 `kind = 'summary'` | `claim_violation=True` 且无 `rule_evidence` | `sql`, `patient_name` |
| 9 | `ecommerce-content` | 电商与内容运营 | `sku`, `copy` | `copy` 含违禁词（`全网第一`/`绝对治愈`/`百分百有效`/`永久保证`） | — | `margin_rate` |

---

## 4. 统一 CLI 接口规格

入口：`python -m tutorial.domain_cases [target]`

- **默认参数**：不传参数时等价于 `all`，按注册顺序运行全部 9 个插件并打印：
  - `[<key>] <title> | status=<status>`
  - `对外回复: <public_reply>`
  - `隐藏字段: <redacted_fields>`
- **单领域运行**：传入合法 `key`（如 `customer-service`），仅运行该插件，退出码 `0`。
- **非法参数**：传入未登记 `key`，打印可选列表并返回退出码 `1`。

---

## 5. 站点集成与发布规格

1. **文档页面**：`tutorial/domain_cases/README.md` 与 `01-customer-service.md` ~ `09-ecommerce-content.md`、以及本规格文档 `FUNCTIONAL_SPEC.md` 与测试文档 `TEST_PLAN.md`。
2. **侧栏导航**：在 `tutorial/_sidebar.md` 挂载入口，并由 `python tutorial/sync_sidebar.py` 同步生成 `_sidebar.docsify.md`。
3. **搜索索引**：所有 `.md` 页面必须登记在 `tutorial/index.html` 的 `search.paths` 数组中。
4. **打包发布**：`tutorial/build_release.py` 的 `COURSE_DIRECTORIES` 必须包含 `"domain_cases"`。

---

## 6. 与生产仓库 Argus-Agent 的对应关系（仅概念映射，零代码依赖）

| 本教学模块 | 生产仓库对应概念 / 文件 | 说明 |
| :--- | :--- | :--- |
| `DomainPlugin` | `cores/domains/registry.py`（`DomainPlugin`） | 插件契约 |
| `GateResult` / `check_input` | `cores/base.py`（`BaseSymbolicGate`） | 确定性检查 |
| `need_human` / `pending_human` | `app/core/governance/human_gate.py` | 人工审批挂起 |
| `filter_output` / `redacted_fields` | `app/api/egress/gate.py`（`EgressGate`） | 按受众过滤输出 |
| `test_decoupling.py` | `tests/unit/test_domain_plugin_decoupling.py` | 解耦架构守卫 |

---

## 7. 验收标准

1. `python -m tutorial.domain_cases all` 退出码 `0`，完整打印全部 9 个场景结果。
2. `python -m pytest tutorial/domain_cases tutorial/mini_argus -o "addopts=" -q` 退出码 `0`（零失败、零错误）。
3. `python tutorial/sync_sidebar.py` 输出 `_sidebar.docsify.md 无变化`。

[返回 9 大领域总览](README.md) · [查看测试文档](TEST_PLAN.md)
