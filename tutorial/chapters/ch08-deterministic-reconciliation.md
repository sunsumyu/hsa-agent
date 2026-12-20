> 源码精读沿用旧编号。返回新主线 [第 10 章](../course/10.md) · [第 14 章](../course/14.md)。示例使用合成数据，仅演示待核查线索。

# 第 8 章 确定性对账与结构化报告渲染（REPORTER）

> **本章学习目标**
> 1. 理解确定性对账规则：为什么不能让大模型口算违规笔数与涉案金额。
> 2. 阅读 `row_totals_extractor.py`，掌握用 `sqlglot` AST 识别聚合列、排除药品数量 `cnt` 误判，以及剥离 `UNION ALL` / `ROLLUP` 汇总尾行防重复计数。
> 3. 阅读 `report_renderer.py`，理解五章节分工怎样把 LLM 输出压缩到约 150~300 字，避免长报告被截断。
> 4. 理解零发现基线（Zero-Findings Baseline）、敏感字段脱敏与法条引文核验。

---

## 8.1 让大模型写整篇报告并算数，为什么容易出问题？

当 ClickHouse 查出几百条违规明细后，最直觉的做法是把结果塞给大模型：“请帮我生成一份包含任务背景、核查口径、明细表格、汇总金额和风险评级的完整审计报告。”

在生产中，这种做法会同时带来三个问题：

1. **金额对不上账**：大模型按 Token 逐字预测，不会做精确浮点累加；更糟的是，如果 SQL 末尾用了 `UNION ALL` 或 `WITH ROLLUP` 带了一行“全局汇总”，大模型（甚至写得粗糙的 Python `sum()`）会把明细行和汇总行加在一起，算出**两倍的涉案金额**。
2. **报告被截断**：明细一多，模型输出还没写到“核查结论”和“风险评级”就撞上了 `max_tokens` 上限，整份报告中途结束。
3. **引用不存在的法条**：模型在总结时编造一个“根据《医保基金监管条例》第 88 条”，但法规原文里根本没有这一条。

Argus-Agent 把 `REPORTER` 拆成两套确定性引擎：**底层对账引擎 `row_totals_extractor.py`** + **五章节渲染引擎 `report_renderer.py`**。

---

## 8.2 源码精读：`row_totals_extractor.py` 如何精确对账

打开 `domains/hsa/reporting/row_totals_extractor.py`，它的核心出口是：

```python
extract_db_totals(db_rows, sql=None, gt_count=0, gt_sum=0.0) -> Tuple[int, float]
```

在这个函数背后，有三个根据医保真实数据总结出来的处理方式。

### 1. 用 `sqlglot` AST 优先识别 `COUNT(...)` 与 `SUM(...)` 别名

大模型给聚合列起的别名五花八门（有时叫 `total_amt`，有时叫 `sum_fee`，有时叫 `违规总金额`）。与其纯靠猜字段名，`detect_count_column` 和 `detect_amount_column` 会先用 `sqlglot` 解析执行过的 SQL 投影列，直接找到包含 `exp.Count` 或 `exp.Sum` 的准确别名：

```python
# 源码位置：domains/hsa/reporting/row_totals_extractor.py
parsed = sqlglot.parse_one(sql, read="clickhouse")
if parsed:
    for s in parsed.selects:
        alias = s.alias_or_name
        if alias and alias in first_row:
            if any(isinstance(node, exp.Sum) for node in s.walk()):
                amount_col = alias
                break
```

### 2. 严格排除 `cnt` 字段

在 `fqz_fymx_test` 明细表里，有一个物理字段叫 `cnt`——它代表的是**某条处方开的药品数量（比如 2 盒）**，而不是**违规记录笔数**。代码里有明确注释：

```python
# 源码位置：domains/hsa/reporting/row_totals_extractor.py
# 2. 泛化模式匹配（严格排除 cnt，fqz_fymx_test.cnt 为药品数量）
if col_lower == "cnt":
    continue
```

如果把 `cnt` 误当成记录数去统计，整份报告的“违规笔数”就会全部算错。

### 3. 剥离 `UNION ALL` / `ROLLUP` 汇总尾行，避免双倍计数

模块定义了 `SUMMARY_MARKERS = ("全局汇总", "全库总计", "汇总", "总计", "合计")`。当结果集中同时包含明细行和汇总尾行时，对账器会识别并剥离汇总标记行，避免把明细与总计重复累加。

---

## 8.3 五章节确定性分工：`report_renderer.py`

打开 `domains/hsa/reporting/report_renderer.py`，报告按五章分工生成：

> **数据过滤、表格拼接、风险评级由 Python 代码完成；LLM 只负责撰写约 150~300 字的结论。**

```mermaid
flowchart LR
    DATA["底层确定性输入\nuser_question / sql_query / raw_data / total_amount / finding_count"] --> C1["第一章 审计任务\nPython 确定性生成"]
    DATA --> C2["第二章 核查口径\nPython 确定性生成"]
    DATA --> C3["第三章 核查数据发现\nPython 生成脱敏 Markdown 表格（限前 10 行）"]
    DATA --> C4["第四章 核查结论\n仅此处调用 LLM（150~300 字）\n+ 法条引文核验"]
    DATA --> C5["第五章 风险评级\nPython 按金额/条数阈值确定性计算"]
    C1 & C2 & C3 & C4 & C5 --> OUT["RenderedReport\n五章节报告"]
```

这种设计带来四个直接的好处：

1. **避免长报告截断**：LLM 只需要输出 150~300 字的第四章结论，再复杂的查询也不会撞 `max_tokens`。
2. **字段自动脱敏**：`SENSITIVE_FIELDS = {"psn_name", "certno", "phone", "addr", "org_name", "fixmedins_name", "id_card", "tel"}` 在渲染第三章证据表格时自动脱敏保护隐私。
3. **风险评级客观一致**：`DEFAULT_RISK_THRESHOLDS`（高风险：金额 ≥ 50,000 或笔数 ≥ 10；中风险：金额 ≥ 10,000 或笔数 ≥ 3；其余低风险）由 Python 直接计算，不会出现“今天模型心情好评个高风险，明天同样数据评个低风险”。
4. **零发现基线**：当 `finding_count == 0` 时，由 `build_zero_finding_boundary` 明确输出合规边界说明，如实交付“本次核查未发现违规记录”的客观事实。

---

## 8.4 法条引用溯源：引文核验

在渲染第四章（唯一由 LLM 撰写的章节）时，`report_renderer.py` 没有放任大模型自由引用法条，而是加了一道 `_apply_citation_guardrail`：

```python
# 源码位置：domains/hsa/reporting/report_renderer.py
guard_res = enforce_citation_grounding(
    llm_conclusion, full_ledger, strict=True, include_internal_metadata=include_internal_metadata
)
conclusion_out = guard_res.sanitized_text
```

它会把 LLM 结论中提到的法条与本轮真实检索到的法规台账（`full_ledger`）逐条比对：

- 有真实检索依据的法条放行并入库留痕（`citation_store`）；
- 模型编造的法条直接拦截清理，并记录 `blocked_citation_count`；
- 默认用户视图隐藏 `[向量库实查]`、`[静态规则兜底]` 等内部技术标签，保持最终报告干净易读。

---

## 8.5 动手实验：离线验证确定性对账与报告渲染

运行以下不调用大模型的单测，验证 `UNION ALL` 尾行剥离、对账统计、零发现基线与法条引文门禁：

```powershell
pytest tests/unit -k "row_totals or report_renderer or citation_guardrail" -o "addopts="
```

---

## 8.6 本章小结与思考题

`REPORTER` 用 Python 生成五部分报告中的四部分。模型负责撰写核查结论，程序再核验其中的法条引文。金额和笔数可从底层数据重算。

### 课后思考

1. 如果业务方希望报告里展示某家医院的真实机构名称（用于内部稽核点名），但依然要对患者个人隐私（姓名、身份证号、手机号）脱敏，你在 `AuditReportRenderer` 的初始化参数里应该如何配置？
2. 为什么说「确定性对账」必须直接核算数据库返回的底层明细行（`raw_data`），而不能去解析 LLM 文本里提到的数字？

---

报告生成后，出站组件还要按规则区分可交付正文和内部诊断信息。下一章介绍 `EgressGate`。

---

[返回学习路线](../README.md) · [经典场景与自测问题清单](../extra/classic-scenarios-and-questions.md)
