# 02 销售与营销（CRM）Agent

> 目标：自动生成客户报价时守住折扣红线，群发前要求主管确认，并隐藏成本底价。

## 核心风险

- **乱给低价**：模型为了促单，可能答应低于成本线的折扣。
- **误群发打扰客户**：未经确认直接向几百位客户发送营销消息，容易引发投诉或封号。
- **泄露底价**：在生成报价单时把内部成本线一起带出去。

## 插件如何接入共用内核

对应代码：`tutorial/domain_cases/cases_part1.py`（插件键名 `sales-crm`）。

- **输入检查 `_crm_check`**：折扣低于 7 折直接拦截；`batch_size > 100` 且未标记 `campaign_approved` 时转人工确认。
- **业务执行 `_crm_exec`**：按挂牌价与折扣确定性计算报价。
- **输出过滤 `_crm_filter`**：对外只输出客户名与报价，隐藏 `cost_floor`。

## 动手运行

```powershell
python -m tutorial.domain_cases sales-crm
```

```python
from tutorial.domain_cases import ALL_PLUGINS, run_domain

p = ALL_PLUGINS["sales-crm"]
print(run_domain(p, {"customer": "C", "list_price": 1000, "discount_rate": 0.5}).status)  # blocked
print(run_domain(p, {"customer": "C", "list_price": 1000, "batch_size": 500}).status)     # pending_human
```

## 对应 Argus-Agent 源码

- 规则拦截模式：`cores/base.py`（`BaseSymbolicGate` / `BaseRuleEngine`）
- 确认令牌与审批：`app/core/governance/human_gate.py`

[上一篇：客服与售后](01-customer-service.md) · [返回总览](README.md) · [下一篇：研发与 IT 运维](03-devops-it.md)
