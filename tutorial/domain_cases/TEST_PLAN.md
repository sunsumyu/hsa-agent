# 9 大业务领域教学插件：测试文档（Test Plan）

> **定位**：本文档定义 [tutorial/domain_cases/](README.md) 的测试接缝、用例矩阵、运行命令与验收判据，对应功能规格见 [FUNCTIONAL_SPEC.md](FUNCTIONAL_SPEC.md)。
>
> **测试原则（`/ask-matt` → `/tdd`）**：只测公开接缝（`run_domain`、`main`、`ALL_PLUGINS`、模块 AST 依赖与 Docsify 索引），不耦合内部私有函数，预期值来自独立规格与手算结果。

---

## 1. 测试接缝（Seams Under Test）

| 接缝 | 入口 | 观察什么 | 测试文件 |
| :--- | :--- | :--- | :--- |
| **Seam 1：插件注册表** | `ALL_PLUGINS` / `SAMPLE_PAYLOADS` | 插件数量为 9、样本键集完全一致 | `test_domain_cases.py` |
| **Seam 2：共用执行主干** | `run_domain(plugin, payload, human_approved=...)` | 状态（`done` / `pending_human` / `blocked`）、对外回复、隐藏字段不泄露且留在 `internal_trace` | `test_domain_cases.py` |
| **Seam 3：统一 CLI** | `registry.main(argv)` | `["all"]` 返回 `0` 并包含首尾插件输出；未知域名返回 `1` | `test_domain_cases.py` |
| **Seam 4：解耦架构边界** | `ast.parse(...)` 扫描 `core.py`、`cases_part1.py`、`cases_part2.py` | 零生产依赖（`app`/`domains`/`cores`）、插件之间零互导 | `test_decoupling.py` |
| **Seam 5：教程站点契约** | `_sidebar.md`、`_sidebar.docsify.md`、`index.html` | 所有页面可点击、侧栏同步、搜索索引覆盖全部新增 `.md` 页面 | `tutorial/mini_argus/test_course.py` |

---

## 2. 自动化测试用例矩阵

### 2.1 `tutorial/domain_cases/test_domain_cases.py`（12 条）

| 测试函数 | 覆盖范围 | 关键断言 |
| :--- | :--- | :--- |
| `test_all_9_plugins_registered` | 注册完整性 | `len(ALL_PLUGINS) == 9`，`set(ALL_PLUGINS) == set(SAMPLE_PAYLOADS)` |
| `test_all_9_samples_pass_and_redact_internal_fields` | 9 个场景正向路径 + 脱敏 | 全部 `status == "done"`；`redacted_fields` 非空且对应键存在于 `internal_trace` |
| `test_customer_service_gate` | 客服退款 | `-1` → `blocked`；`80000` → `pending_human`；`human_approved=True` → `done` |
| `test_sales_crm_gate` | 销售 CRM | 折扣 `0.5` → `blocked`；`batch_size=500` → `pending_human` |
| `test_devops_it_gate` | 研发运维 | `rm -rf /` → `blocked`；`env="prod"` → `pending_human`；输出不含 `ops-secret-token` |
| `test_finance_audit_gate` | 财务对账 | 同发票号金额冲突 → `blocked`；合成样本排除汇总行得 `2 张发票` / `21.00 元` |
| `test_legal_compliance_gate` | 法务合规 | 含《合同法》→ `blocked`；引文不在原文中 → `blocked` |
| `test_hr_gate` | 人力资源 | `仅限男性` → `blocked`；缺 `policy_version` → `blocked`；输出不含 `13800000000` |
| `test_procurement_gate` | 采购供应链 | `qty=0` → `blocked`；`200 * 1000` → `pending_human` |
| `test_healthcare_gov_gate` | 医疗与政务 | `DROP TABLE` → `blocked`；`kind = 'summary'` → `blocked`；无依据认定违规 → `pending_human`；样本输出 `3 笔明细` / `32.20 元` 且不含 `SELECT` |
| `test_ecommerce_content_gate` | 电商内容 | `全网第一好用` → `blocked`；输出不含 `0.42` |
| `test_cli_runs_all_and_rejects_unknown` | CLI 入口 | `main(["all"]) == 0` 且打印 `[customer-service]` 与 `[ecommerce-content]`；`main(["no-such-domain"]) == 1` |

### 2.2 `tutorial/domain_cases/test_decoupling.py`（2 条）

| 测试函数 | 检查内容 | 失败含义 |
| :--- | :--- | :--- |
| `test_core_has_no_domain_imports` | 扫描 `core.py` AST | 共用内核反向依赖了业务插件或生产代码 |
| `test_domain_plugins_do_not_couple_to_prod_or_other_plugins` | 扫描 `cases_part1.py` / `cases_part2.py` AST | 插件间出现耦合，或反向依赖了 `app`/`domains`/`cores`/`registry` |

### 2.3 站点一致性检查（复用 `tutorial/mini_argus/test_course.py`）

- 校验所有 `.md` 页面在 `tutorial/index.html` 的 `search.paths` 中已登记。
- 校验 `_sidebar.md` 与 `_sidebar.docsify.md` 同步，且站内相对 Markdown 链接无死链。

---

## 3. 运行命令与验收标准

在仓库根目录执行：

```powershell
# 1. 运行 9 大场景 + 教程主线全量测试（离线，无需密钥与数据库）
python -m pytest tutorial/domain_cases tutorial/mini_argus -o "addopts=" -q

# 2. 手动运行 CLI 演示
python -m tutorial.domain_cases all

# 3. 检查侧栏生成文件是否同步
python tutorial/sync_sidebar.py

# 4. 校验文档中的 9 个场景测试是否通过
python -m pytest tutorial/domain_cases -o "addopts=" -q
```

**通过标准**：以上命令退出码全部为 `0`；第 1 条输出无 `FAILED` 与 `ERROR`；第 3 条输出 `_sidebar.docsify.md 无变化`。

---

## 4. 已知未覆盖范围（升级为真实 MVP 时必补）

本测试套件聚焦教学契约与解耦边界，以下能力刻意留待后续独立真实项目阶段补齐：

1. **真实外部依赖测试**：LLM 超时/429 退避、数据库连接池失败降级、真实 PDF/OCR 解析。
2. **并发与幂等性测试**：重复提交审批令牌、并发退款/下单扣减、分布式锁。
3. **安全红队测试**：提示词注入绕过、变体违禁词、同义绕过（如“限 28 岁以下”或变形 SQL）。
4. **权限与租户隔离测试**：服务端身份校验（非客户端请求头）、跨租户/跨用户串读拦截。
5. **前端端到端交互测试**：Docsify 页面在浏览器中的搜索、翻页与折叠块人工抽检。

[返回 9 大领域总览](README.md) · [查看功能规格](FUNCTIONAL_SPEC.md)
