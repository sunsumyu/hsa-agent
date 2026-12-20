# 08 医疗与政务 Agent（Argus 医保域）

> 目标：只允许只读 SQL，禁止仅查汇总行统计金额，缺少规则依据时转人工复核，并隐藏 SQL 与患者姓名。

## 核心风险

这就是本教程主线 **Argus-Agent 医保稽查域**对应的业务方向：
- **越权写库**：`DROP` / `DELETE` 等破坏性语句必须在执行前拦截。
- **统计口径错误**：把明细行和汇总行一起累加，或只查汇总行当作明细证据。
- **误下结论**：缺少业务规则与证据时，不能直接把“线索”写成“违规认定”。
- **敏感信息外泄**：SQL 语句、表名与患者姓名不能直接发给普通用户。

## 插件如何接入共用内核

对应代码：`tutorial/domain_cases/cases_part2.py`（插件键名 `healthcare-gov`）。

- **输入检查 `_med_check`**：拦截非只读 SQL 与 `kind = 'summary'` 统计；若要求直接作出违规认定但缺少 `rule_evidence`，转人工复核（`pending_human`）。
- **业务执行 `_med_exec`**：仅筛选明细行计算笔数与金额（合成样本为 3 笔、32.20 元）。
- **输出过滤 `_med_filter`**：隐藏 `sql` 和 `patient_name`。

## 动手运行

```powershell
python -m tutorial.domain_cases healthcare-gov
```

## 对应 Argus-Agent 源码

- SQL 安全审查：`app/skills/security/security.py`（`SQLGuardian`）
- 明细复算：`domains/hsa/reporting/row_totals_extractor.py`
- 出口控制：`app/api/egress/policy.py`、`app/api/egress/gate.py`

[上一篇：采购与供应链](07-procurement.md) · [返回总览](README.md) · [下一篇：电商与内容运营](09-ecommerce-content.md)
