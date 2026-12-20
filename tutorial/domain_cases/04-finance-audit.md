# 04 财务与审计 Agent

> 目标：对账时排除汇总行，同一发票号出现不同金额时直接拦下，并由代码精确复算。

## 核心风险

这是和 **Argus 医保域**结构最接近的通用业务：
- 明细表里经常混着“小计/汇总”行，不区分就会把金额算成两倍。
- 同一张发票号重复报销且金额不一致时，必须直接报错停下，而不是静默覆盖。

## 插件如何接入共用内核

对应代码：`tutorial/domain_cases/cases_part1.py`（插件键名 `finance-audit`）。

- **输入检查 `_fin_check`**：只看 `kind == "detail"` 的行；发现同一 `invoice_id` 对应不同金额时直接 `blocked`。
- **业务执行 `_fin_exec`**：按发票号去重，用整数“分”精确汇总，避免浮点误差。
- **输出过滤 `_fin_filter`**：对外只输出发票张数与合计金额，隐藏 `raw_rows`。

## 动手运行

```powershell
python -m tutorial.domain_cases finance-audit
```

```python
from tutorial.domain_cases import ALL_PLUGINS, SAMPLE_PAYLOADS, run_domain

p = ALL_PLUGINS["finance-audit"]
print(run_domain(p, SAMPLE_PAYLOADS["finance-audit"]).public_reply)  # 核对去重后共 2 张发票，合计 21.00 元。
```

## 对应 Argus-Agent 源码

- 去汇总行与复算：`domains/hsa/reporting/row_totals_extractor.py`
- 跨文档金额矛盾检查：`domains/legal/documents/cross_doc_auditor.py`

[上一篇：研发与 IT 运维](03-devops-it.md) · [返回总览](README.md) · [下一篇：法务与合规](05-legal-compliance.md)
