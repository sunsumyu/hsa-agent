# 9 大业务领域实战：一套共用内核跑通全部场景

主线 20 章用**医保稽查**讲透了生产级 Agent 为什么需要输入检查、规则门禁、人工审批和出口过滤。这组专题把同一套共用内核（`tutorial/domain_cases/core.py`，对应仓库里的 `cores/base.py` 与 `app/api/egress/`）横向接到 **9 个主流企业业务场景** 上：

> **换业务只换插件（`check_input`、`execute`、`filter_output`），不改主干 `run_domain`。**

所有示例均使用合成数据，无需调用模型 API、无需启动数据库，可离线一键运行。

> **配套文档**：[功能规格文档（FUNCTIONAL_SPEC.md）](FUNCTIONAL_SPEC.md) · [测试文档（TEST_PLAN.md）](TEST_PLAN.md) · [9 大生产级功能拆分（PRODUCTION_BREAKDOWN.md）](PRODUCTION_BREAKDOWN.md)

## 一键跑完全部 9 个场景

```powershell
python -m tutorial.domain_cases all
```

也可以只跑单个场景（如 `python -m tutorial.domain_cases customer-service`），或直接跑完整断言测试：

```powershell
python -m pytest tutorial/domain_cases -o "addopts=" -q
```

## 9 大业务场景总览

| # | 业务领域 | 插件键名 | 教程页面 | 核心检查与输出隔离 |
| :-: | :--- | :--- | :--- | :--- |
| 1 | 客服与售后 | `customer-service` | [01 客服与售后 Agent](01-customer-service.md) | 负数拦截、大额退款人工审批、隐藏内部风控备注 |
| 2 | 销售与营销（CRM） | `sales-crm` | [02 销售与营销 Agent](02-sales-crm.md) | 折扣红线、群发审批、隐藏成本底价 |
| 3 | 研发与 IT 运维 | `devops-it` | [03 研发与 IT 运维 Agent](03-devops-it.md) | 高危命令拦截、生产变更确认、隐藏执行凭据 |
| 4 | 财务与审计 | `finance-audit` | [04 财务与审计 Agent](04-finance-audit.md) | 排除汇总行、发票金额冲突校验、隐藏原始明细 |
| 5 | 法务与合规 | `legal-compliance` | [05 法务与合规 Agent](05-legal-compliance.md) | 已废止旧法拦截、引文原文核验、隐藏案件私有归属 |
| 6 | 人力资源（HR） | `hr` | [06 人力资源 Agent](06-hr.md) | 禁用受保护属性筛选、制度版本校验、隐藏手机与证件号 |
| 7 | 采购与供应链 | `procurement` | [07 采购与供应链 Agent](07-procurement.md) | 数量/单价校验、大额审批、隐藏其他供应商报价 |
| 8 | 医疗与政务 | `healthcare-gov` | [08 医疗与政务 Agent](08-healthcare-gov.md) | 只读 SQL、禁止只查汇总行、无依据转人工、隐藏 SQL 与姓名 |
| 9 | 电商与内容运营 | `ecommerce-content` | [09 电商与内容运营 Agent](09-ecommerce-content.md) | 夸大宣传词拦截、隐藏商品毛利率 |

## 共用内核长什么样？

打开 `tutorial/domain_cases/core.py`，主干只有三步：

1. `plugin.check_input(payload)`：确定性检查。不通过时区分两种去向——`blocked`（直接拒绝）或 `pending_human`（等人工确认）。
2. `plugin.execute(payload)`：只有检查通过（或人工已确认）才真正执行业务计算。
3. `plugin.filter_output(raw_result)`：生成对外回复，同时显式列明被隐藏的内部字段（类似 `EgressGate`）。

这正是 [第 18 章：共用模块与领域插件](../course/18.md) 所讲的插件化设计在真实多业务中的用法。

## 7 大独立生产级实战项目（基于 Argus 通用底座，零反向耦合）

除上述 9 个单文件教学插件外，我们在 `tutorial/projects/` 下为 7 个非主仓业务场景提供了**完整独立可运行的 Agent 项目**（单向复用 `cores/base.py`、`cores/domains/registry.py`、`app/api/egress/` 与 LangGraph `StateGraph`，含 YAML 规则引擎、BM25 混合检索、分级 SSE 流式出口、内置 HTML 工作台与 `DomainPlugin` 适配器；#5 法务合规与 #8 医疗政务分别位于主仓 `domains/legal/` 与 `domains/hsa/`）：

| # | 独立项目 | 启动端口 | 内置工作台 | 真实 PG / 开源系统适配器 |
| :-: | :--- | :---: | :--- | :--- |
| 1 | [customer-service](../projects/customer-service/README.md) | `8010` | `/cs/workbench` | `daxpay_pg_adapter.py`（`dax_pay_demo` 读写 + `FOR UPDATE` 行锁退款） |
| 2 | [sales-crm](../projects/sales-crm/README.md) | `8011` | `/crm/workbench` | `jzo2o_crm_pg.py`（PG 演示）+ `twenty_crm_adapter.py`（[twentyhq/twenty](https://github.com/twentyhq/twenty)） |
| 3 | [devops-it](../projects/devops-it/README.md) | `8012` | `/ops/workbench` | `pg_health_adapter.py`（PG 只读巡检）+ `keep_ops_adapter.py`（[keephq/keep](https://github.com/keephq/keep)） |
| 4 | [finance-audit](../projects/finance-audit/README.md) | `8013` | `/fin/workbench` | `daxpay_reconcile_pg.py`（整数分渠道对账）+ `tradingagents_audit_pg.py`（千万级行情只读审计） |
| 6 | [hr](../projects/hr/README.md) | `8014` | `/hr/workbench` | `jzo2o_staff_pg.py`（脱敏员工）+ `horilla_hr_adapter.py`（[horilla/horilla-hr](https://github.com/horilla/horilla-hr)） |
| 7 | [procurement](../projects/procurement/README.md) | `8015` | `/proc/workbench` | `jzo2o_vendor_pg.py`（供应商准入）+ `inventree_proc_adapter.py`（[inventree/InvenTree](https://github.com/inventree/InvenTree)） |
| 9 | [ecommerce-content](../projects/ecommerce-content/README.md) | `8016` | `/ecom/workbench` | `jzo2o_pim_pg.py`（SKU 标价）+ `medusa_ecom_adapter.py`（[medusajs/medusa](https://github.com/medusajs/medusa)） |

*(注：Windows 下请直接用 `python tutorial/projects/<项目>/<入口>.py` 启动，脚本内置 `WindowsSelectorEventLoopPolicy` + `loop="none"` 防 `WinError 10014`。)*

[返回学习路线](../README.md) · [源码精读第 13 章](../chapters/ch13-generic-core-and-legal-domain.md)
