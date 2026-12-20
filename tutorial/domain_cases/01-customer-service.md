# 01 客服与售后 Agent

> 目标：处理退款申请时，拦住非法金额，大额退款交人工审批，并隐藏内部风控备注。

## 为什么不能直接让模型办退款？

客服场景里最常见的翻车不是“说话不好听”，而是模型顺着用户情绪直接答应退款——比如退回负数金额、或者超过授权额度的大额赔付，还会把“低风险用户、毛利损失 12 元”这类内部备注直接发给买家。

## 插件如何接入共用内核

对应代码：`tutorial/domain_cases/cases_part1.py`（插件键名 `customer-service`）。

- **输入检查 `_cs_check`**：金额 `< 0` 直接拦截（`blocked`）；超过 500 元转人工确认（`pending_human`）。
- **业务执行 `_cs_exec`**：按分换算成元，生成对外结果与内部风控字段。
- **输出过滤 `_cs_filter`**：只向用户返回订单号与退款金额，隐藏 `internal_note` 和 `risk_tag`。

## 动手运行

```powershell
python -m tutorial.domain_cases customer-service
```

在 Python 中复现拦截与人工审批：

```python
from tutorial.domain_cases import ALL_PLUGINS, run_domain

p = ALL_PLUGINS["customer-service"]
print(run_domain(p, {"order_id": "O1", "refund_cents": -1}).status)        # blocked
print(run_domain(p, {"order_id": "O1", "refund_cents": 80000}).status)     # pending_human
print(run_domain(p, {"order_id": "O1", "refund_cents": 80000}, human_approved=True).status)  # done
```

## 对应 Argus-Agent 源码

- 人工确认：`app/core/governance/human_gate.py`
- 出口过滤：`app/api/egress/gate.py`

[返回 9 大领域总览](README.md) · [下一篇：销售与营销](02-sales-crm.md)
