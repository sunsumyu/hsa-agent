# 真实模块的离线运行轨迹

这页展示一次实际调用项目函数的输出。输入是合成数据，取证后的状态由脚本手工注入。各函数确实运行了，但它们之间并未运行完整 LangGraph，也没有调用模型、数据库、SQL 安全门禁或出口门禁。指代案例与后续对账样本分别用于展示两个独立函数，不能当作同一业务请求的完整轨迹。

在 Argus-Agent 仓库根目录运行：

```powershell
python -X utf8 -m tutorial.trace_real_modules
```

首次导入会初始化项目组件，可能耗时较长。脚本会输出初始化日志以及下面这些教学标签；日志时间和内容会随环境变化。

## 先理解一句追问

输入给 `coreference_rewriter.resolve_coreference` 的当前问题是“在上述违规记录中，其月度结算趋势如何？”，历史记录里的上一轮问题为“请排查示例医院2024年分解住院的情况”。实际返回：

```json
{"entities": [], "resolved_query": "在『示例医院2024年分解住院』的违规记录中，其月度结算趋势如何？", "turn_type": "QUERY"}
```

这里的 `resolved_query` 是经过规则处理后的问题，`turn_type` 表明这一轮属于查询。空 `entities` 表示本次返回没有绑定实体列表。函数只负责这一段处理，后续节点仍要决定怎样查询。

## 观察路由与对账

脚本把 `{"metadata": {}, "retry_count": 0}` 分别传给两个真实路由函数，实际返回 ALIGNER 下一节点为 `PLANNER`，PLANNER 下一节点为 `SQLEXEC`。这是手工提供的状态，并非规划器实跑生成的计划。

接着脚本模拟取证成功，手动将一条合成明细写入状态：

```json
{"error_log": null, "raw_data": [{"det_item_fee_sumamt": 100.0, "visit_id": "V001"}], "sql_validated": true}
```

`route_sqlexec_post` 对这个状态返回 `CONSOLIDATOR`。脚本再把同一明细交给真实的 `extract_db_totals`，实际返回 `{"amount_yuan": 100.0, "count": 1}`。这证明对账函数如何处理输入行，不能证明该行来自已通过门禁的真实数据库查询。

## 再看失败分支

脚本另取一份状态，将 `sql_validated` 改为 false、`raw_data` 清空，并设置 `error_log` 为“SQL 字段不存在”，重试计数为 0。在显式传入 `max_retries=1` 的情况下，真实路由函数返回 `CRITIC`。这里没有实际执行失败的 SQL。

继续阅读 [第 4 章路由](course/04.md)、[第 5 章上下文](course/05.md)、[第 9 章纠错](course/09.md)和[第 10 章对账](course/10.md)。
