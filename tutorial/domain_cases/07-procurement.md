# 07 采购与供应链 Agent

> 目标：校核数量与单价必须为正数，大额采购单自动转部门总监审批，并隐藏其他供应商的报价。

## 核心风险

- **异常下单**：数量为 0 或负数、单价错误时不能生成采购单。
- **越权大额支出**：超过审批阈值的订单必须人工确认。
- **商业机密泄露**：给供应商 A 发采购单时，不能把竞品供应商的报价一起带上。

## 插件如何接入共用内核

对应代码：`tutorial/domain_cases/cases_part2.py`（插件键名 `procurement`）。

- **输入检查 `_proc_check`**：`qty <= 0` 或 `unit_price <= 0` 直接拦截；总额 `> 100,000` 元转人工审批（`pending_human`）。
- **业务执行 `_proc_exec`**：由确定性代码计算采购总额。
- **输出过滤 `_proc_filter`**：隐藏 `other_vendor_bid`。

## 动手运行

```powershell
python -m tutorial.domain_cases procurement
```

## 对应 Argus-Agent 源码

- 人工审批流：`app/core/governance/human_gate.py`
- 确定性金额计算：参考 `domains/hsa/reporting/row_totals_extractor.py` 与 `domains/legal/gates/legal_calculators.py`

[上一篇：人力资源](06-hr.md) · [返回总览](README.md) · [下一篇：医疗与政务](08-healthcare-gov.md)
