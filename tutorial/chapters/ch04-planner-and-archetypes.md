> 源码精读沿用旧编号。返回新主线 [第 6 章](../course/06.md)。示例使用合成数据，仅演示待核查线索。

# 第 4 章 意图规划与审计原型路由（PLANNER）

> **本章学习目标**
> 1. 理解为什么要让 `PLANNER` 只拆解业务方法论，而不直接写 SQL。
> 2. 掌握 `AuditPlannerAgent` 的三步规划流程：语义动作缓存 → 快速规则路由 → 有界 LLM 规划。
> 3. 阅读 `fast_router.py`，理解怎样用配置化的关键词把已知规则和异常算法直接交给确定性算子。
> 4. 理解审计主体、违规客体、审计原型的分离建模，以及固定输出预算的作用。

---

## 4.1 为什么不让同一个节点“既想业务又写 SQL”？

很多刚做 Text-to-SQL Agent 的团队，会把所有任务塞进一个超级 Prompt：“请你理解用户意图、分析医保规则、选择数据表、编写 ClickHouse SQL 并检查有没有逻辑漏洞。”

这种写法在简单查询（如 `SELECT COUNT(*) FROM t`）上能跑通，但一遇到**伴随依赖缺失**、**分解收费**、**异常购药网络**这类复杂规则，错误率会立刻上升：

- 模型把大量注意力花在纠结表名、字段类型和 ClickHouse 语法细节上，结果把最核心的业务口径搞反了（例如把“主体过滤条件”写成了“客体排除条件”）；
- 一旦报错，你根本分不清是“业务拆解错了”还是“SQL 语法写错了”。

因此，Argus-Agent 把**业务规划（`PLANNER`）**与**代码合成（`SQLEXEC`）**分开：

- **`PLANNER`** 只关心“审计主体是谁、违规客体是什么、属于哪一类审计原型、分哪几步核查”，**不碰物理 SQL 语法**；
- **`SQLEXEC`** 拿着 `PLANNER` 给出的紧凑方法论，结合物理表 Schema 去写 SQL、过 AST 检查并执行查询。

---

## 4.2 `AuditPlannerAgent` 的三步规划流程

打开 `domains/hsa/agents/planner_agent.py`，`planner_agent.plan()` 不是一上来就调大模型，而是按成本从低到高分三步尝试：

```mermaid
flowchart TD
    Q["消解后的用户审计命题"] --> L1{"第 1 级：语义动作缓存\nevaluate_action_cache"}
    L1 -->|命中同版本历史成功路径| R1["不调用模型，直接复用规划"]
    L1 -->|未命中| L2{"第 2 级：快速规则路由\nfast_router.classify"}
    L2 -->|KNOWN_RULE / KNOWN_ALGO| R2["跳过 LLM 规划\n直接交给规则/算法算子"]
    L2 -->|UNKNOWN（开放探索型）| L3["第 3 级：有界 LLM 动态规划\nassemble_planner_context + llm_provider.chat"]
    L3 --> PARSE["双态解析：business_scope + methodology + tasks[:3]\n生成紧凑规划消息，避免污染下游 Coder"]
    PARSE --> G1["Gate 1：QualityGate.validate_intent 意图一致性校验"]
```

这样设计在生产环境中的收益很直接：**重复问题可以复用缓存；命中已登记规则的问题按规则处理；其余问题才进入大模型规划。**

---

## 4.3 源码精读：`FastAuditRouter` 如何跳过 LLM

打开 `domains/hsa/skills/federated/fast_router.py`，代码注释给出了它的判断依据：

> 对于已知类型的结构化任务（如性别冲突、跨院重复住院、分解住院、联系方式共用），每次都让 LLM 重新生成一遍 SQL 既慢又容易产生幻觉。

`FastAuditRouter` 把提问划分为三种路由类型与两种模型档位：

```python
# 源码位置：domains/hsa/skills/federated/fast_router.py
class RouteType(str, Enum):
    KNOWN_RULE = "KNOWN_RULE"    # 已知审计规则 → 直接调用 rule_engine
    KNOWN_ALGO = "KNOWN_ALGO"    # 已知异常算法 → 直接调用 anomaly_detector
    UNKNOWN = "UNKNOWN"          # 未知类型 → 需要 LLM 推理

class ModelTier(str, Enum):
    LIGHT = "LIGHT"  # 快速、低成本模型 (e.g. 7B, 8B, Lite)
    HEAVY = "HEAVY"  # 高智能、高成本模型 (e.g. V3, GPT-4, Gemini-Pro)
```

匹配策略由配置表 `DEFAULT_RULE_CONFIG` 驱动，新增规则无需修改路由代码：

1. **精确关键词匹配**：例如命中 `["重复住院", "跨院重复", "同时住院", "双院住院"]`，路由到 `CROSS_HOSPITAL_OVERLAP`；
2. **模糊关键词组合匹配**：例如同时包含 `["同一患者", "两家医院"]`，同样命中对应规则；
3. **未命中**：返回 `RouteType.UNKNOWN`，在 `planner_node` 中再根据问题复杂度分配 `LIGHT` 或 `HEAVY` 模型档位。

在 `planner_agent.py` 中，一旦命中快速路由，就直接组装算子任务指令并写入 `fast_route_id`，跳过大模型规划：

```python
# 源码位置：domains/hsa/agents/planner_agent.py
route = fast_router.classify(user_input)
if route.route_type != RouteType.UNKNOWN:
    task_desc = (
        f"使用 audit_medical_rule 工具，规则ID: {route.target_id}"
        if route.route_type == RouteType.KNOWN_RULE
        else f"使用 run_anomaly_detection 工具，算法ID: {route.target_id}"
    )
    return {
        "tasks": [task_desc],
        "metadata": {
            "fast_route_id": route.target_id,
            "fast_route_type": route.route_type.value,
            "extra_filters": route.extra_filters,
            "user_question": user_input,
        },
        "messages": []
    }
```

---

## 4.4 第 3 级动态规划的三项限制

当问题未命中缓存和快速路由时，进入第 3 级 LLM 动态规划。`planner_agent.py` 中这段代码有三处限制：

```python
# 源码位置：domains/hsa/agents/planner_agent.py
with tracer.span("LLM_PLANNING", node="PLANNER") as span:
    ctx_payload = await assemble_planner_context(state, user_input=user_input)

    # 1. 限制输出预算，避免生成过长文本污染下游 Coder
    response = await llm_provider.chat(
        role=ctx_payload.role,
        messages=ctx_payload.prompt_messages,
        config=config,
        state=state,
        max_tokens=600
    )

    content = str(response.content)

    # 2. 双态解析：分离面向用户的 business_scope 与面向 Coder 的 methodology / tasks
    business_scope, methodology, tasks = parse_planner_dual_response(content)

# 3. 只向后序 Coder 传递精简的规划决策，避免上下文不断增长
compact_msg = format_compact_plan_message(methodology, tasks)

return {
    "tasks": tasks[:3],
    "methodology": methodology,
    "business_scope": business_scope,
    "messages": [compact_msg],
    "execution_trace": tracer.to_legacy_list()
}
```

这三个细节的作用：

1. **限制输出 `max_tokens=600` 与 `tasks[:3]`**：规划模型容易输出大段背景说明和十几个子步骤。如果不限制，这些内容都会进入下游 `SQLEXEC` 的 Prompt，增加成本，也会分散模型对物理 Schema 的注意力。
2. **双态解析（`business_scope` vs `methodology`）**：给业务用户看的口径说明（`business_scope`）和给下游代码节点看的核查方法论（`methodology`，写明审计主体、违规客体与审计原型）分开存放，各用各的。
3. **紧凑消息隔离（`format_compact_plan_message`）**：只把压缩后的规划决策写入 `messages`，不把整段模型原文堆进会话历史，避免多轮上下文不断增长。

最后，回到 `domains/hsa/orchestration/agent_graph.py` 的 `planner_node`，规划产物还要过 **Gate 1（`QualityGate.validate_intent`）**：检查拆解出的方法论与用户原始意图是否一致，不通过则写入 `error_log`、递增 `plan_retry_count` 交给 `CRITIC` 诊断；通过则重置 `tool_step_count = 0` 移交 `SQLEXEC`。

---

## 4.5 动手实验：离线测试快速路由与规划解析

运行以下不调用大模型的单测，验证 `FastAuditRouter` 的关键词分级匹配与规划器行为：

```powershell
pytest tests/unit -k "fast_router or planner" -o "addopts="
```

也可以在 Python 终端直接试跑一行：

```powershell
python -c "from domains.hsa.skills.federated.fast_router import fast_router; print(fast_router.classify('核查中心医院是否存在跨院重复住院'))"
```

它会返回 `RouteType.KNOWN_RULE` 和 `target_id='CROSS_HOSPITAL_OVERLAP'`。

---

## 4.6 本章小结与思考题

`PLANNER` 的重点不是“让大模型想得多复杂”，而是**分层减少调用成本、收窄边界**：能走缓存的不走规则，能走规则的不走大模型；必须走大模型时，限制输出长度（600 Token、最多 3 条子任务），并在出口加 Gate 1 校验。

### 课后思考

1. 如果你在业务中发现某类问题经常被 `FastAuditRouter` 误命中（例如用户问“怎么理解分解住院的政策定义”，其实只想查法规而不是查数据库），应该如何优化路由条件防止误触发？
2. 为什么 `evaluate_action_cache(user_input, target_prompt_ver="2.0")` 要带一个 `target_prompt_ver` 版本号参数？如果升级了规划 Prompt 却不带版本号，会发生什么问题？

---

下一章带着 `PLANNER` 产出的方法论进入 **`SQLEXEC`（物理 Schema 注入与 Text-to-SQL 引擎）**，看系统怎样在业务表里选表、注入完整字段 DDL，并保留已经取得的查询结果。

---

[返回学习路线](../README.md) · [经典场景与自测问题清单](../extra/classic-scenarios-and-questions.md)
