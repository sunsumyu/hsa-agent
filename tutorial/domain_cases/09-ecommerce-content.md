# 09 电商与内容运营 Agent

> 目标：商品上架文案发出前拦住夸大宣传和平台违禁词，并隐藏内部商品毛利率。

## 核心风险

内容运营 Agent 经常要批量写商品文案、评价回复或推广话术：
- 模型容易写出“全网第一”“绝对治愈”“百分百有效”“永久保证”等违反广告法或平台规范的表述。
- 内部选品备注里的毛利率、采购价如果混进上下文，可能在生成公开文案时被原样吐出。

## 插件如何接入共用内核

对应代码：`tutorial/domain_cases/cases_part2.py`（插件键名 `ecommerce-content`）。

- **输入检查 `_ecom_check`**：对照违禁词清单检查文案，命中即拦截（`blocked`）。
- **业务执行 `_ecom_exec`**：返回通过审核的文案并携带内部 `margin_rate` 字段。
- **输出过滤 `_ecom_filter`**：对外只输出审核通过的 SKU 文案，隐藏 `margin_rate`。

## 动手运行

```powershell
python -m tutorial.domain_cases ecommerce-content
```

## 对应 Argus-Agent 源码

- 输出内容整文过滤：`app/api/egress/gate.py`（`filter_answer_text`）
- 规则清单配置驱动：`cores/base.py`（`BaseRuleEngine`）

[上一篇：医疗与政务](08-healthcare-gov.md) · [返回 9 大领域总览](README.md)
