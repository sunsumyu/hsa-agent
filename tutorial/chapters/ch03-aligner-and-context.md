> 源码精读沿用旧编号。返回新主线 [第 5 章](../course/05.md)。示例使用合成数据，仅演示待核查线索。

# 第 3 章 前置语义对齐与多轮上下文处理（ALIGNER）

> **本章学习目标**
> 1. 理解为什么不能把用户的原始自然语言直接交给 `PLANNER` 或 `SQLEXEC`。
> 2. 了解 `ALIGNER` 节点的处理顺序：指代消解、非取证轮次直通、数据库冷却时直接返回、四步语义对齐与单轮状态复位。
> 3. 看懂 `message_sanitizer.py` 怎样做与业务无关的消息去噪、工具调用配对，以及怎样处理豆包等思考模型历史消息报 `400 InvalidParameter` 的问题。

---

## 3.1 多轮对话中的三个常见问题

在单轮 Demo 里，用户问一句「查一下六盘水市男性患者开具益母草颗粒的明细」，直接进规划节点就能跑。但在真实多轮审计对话中，业务人员第二轮往往会这样追问：

- 「把**上述**结果里，金额排前 3 的医院单独列出来。」
- 「**刚才**那几家卫生室，顺便帮我汇总写进工作底稿。」
- 「你好，你能做什么？」

如果系统没有前置处理，会出现三种故障：

1. **指代丢失**：`PLANNER` 只看到“把上述结果排前 3”，脱离上下文里的实体和条件，写出一张全库排行榜。
2. **上一轮状态残留**：上一轮查完后留下的 `raw_data`、`sql_query`、`sql_validated=True`、`retry_count=1` 如果没有在新一轮开始前清空，路由节点可能误以为“本轮已经取证完毕”，把上一轮的旧结果再返回一次。
3. **思考模型历史消息不兼容**：当模型切换到豆包 / 火山引擎等 Thinking Mode 思考模型时，API 要求历史消息里每一条 `assistant` 消息都必须带非空的 `reasoning_content`。而 LangChain 序列化普通 `AIMessage` 时默认不保存这个字段，第二轮对话发出去就会收到 `400 InvalidParameter`。

Argus-Agent 用两个模块处理这些问题：主图入口 **`ALIGNER`（`aligner_node_orchestrator.py`）** 和无状态消息净化器 **`message_sanitizer.py`**。

---

## 3.2 `ALIGNER` 节点的五步处理流程

打开 `domains/hsa/agents/aligner_node_orchestrator.py`，`orchestrate_aligner_node` 把进入主图的每条请求按固定顺序处理：

```mermaid
flowchart TD
    IN["用户原始输入 + 历史 AuditState"] --> S1["Step 1: _resolve_user_input\n规则指代消解 → 必要时用一次 LLM 改写"]
    S1 --> S2{"Step 2: handle_direct_turn\n是否闲聊 / 便签 / 工作底稿汇编？"}
    S2 -->|是| DIRECT["置位 synthesis_done=True\n跳过 PLANNER/SQLEXEC 直达 REPORTER"]
    S2 -->|否| S3{"Step 3: is_clickhouse_in_cooldown\nClickHouse 是否处于离线冷却窗口？"}
    S3 -->|是| BREAK["置位 infra_error=True\n不调用模型，直接返回降级提示"]
    S3 -->|否| S4{"Step 4: 是否已有 fast_route_id？"}
    S4 -->|是| BYPASS["跳过语义对齐步骤\n直接写入执行层级计划"]
    S4 -->|否| S5["Step 5: _run_semantic_alignment\n四步语义对齐 + L0/L1/L2 定级 + 单轮状态复位"]
```

逐个看这些步骤的作用。

### 1. 规则优先、必要时再用模型改写

```python
# 源码位置：domains/hsa/agents/aligner_node_orchestrator.py
resolved_query, turn_type, key_entities = coreference_rewriter.resolve_coreference(raw_input, state)
if coreference_rewriter.needs_llm_coreference_fallback(raw_input, resolved_query, turn_type, state):
    resolved_query = await coreference_rewriter.llm_fallback_rewrite(raw_input, state, config=config)
```

不是每句话都调用一次模型做改写，而是**先走规则**展开「上述 / 其中 / 刚才」与嫌疑实体，只有规则判定消解不完整时，才触发一次 LLM 改写。这样既省延迟也省 Token。

### 2. 数据库不可用时提前返回（`is_clickhouse_in_cooldown`）

```python
# 源码位置：domains/hsa/agents/aligner_node_orchestrator.py
from domains.hsa.infra.db_conn import is_clickhouse_in_cooldown
if is_clickhouse_in_cooldown():
    safe_msg = "当前智能稽核服务暂时不可用，请稍后重试；如持续异常，请联系系统管理员。"
    return {
        "current_turn_query": user_input,
        "turn_type": turn_type,
        "metadata": {
            **metadata,
            "infra_error": True,
            "synthesis_done": True,
            "direct_response": safe_msg,
        },
        "error_log": safe_msg,
    }
```

如果 ClickHouse 已经不可用并进入冷却窗口，就在 `ALIGNER` 入口直接返回用户可读的提示——**语义对齐和大模型规划都不会触发**，既不浪费调用次数，也不把内部数据库连接报错堆栈暴露给终端用户。

### 3. 单轮状态复位（避免上一轮残留）

在 `_run_semantic_alignment` 的返回值里，可以看到一段复位字段：

```python
# 源码位置：domains/hsa/agents/aligner_node_orchestrator.py
return {
    "current_turn_query": user_input,
    "turn_type": turn_type,
    "metadata": metadata_update,
    "temp_table": temp_table,
    "schema_hint": alignment_report.get("explanation"),
    "messages": normalized_msgs,
    # 单轮临时状态复位，避免上一轮结果影响本轮
    "raw_data": "",
    "sql_query": "",
    "sql_validated": False,
    "error_log": None,
    "retry_count": 0,
    "plan_retry_count": 0,
    "sql_retry_count": 0,
    "tool_step_count": 0,
}
```

多轮 Agent 容易出现难以复现的问题，一个常见来源就是状态残留。把单轮计数器和取证字段在入口节点统一清零，比在下游 5 个节点里各自防御更清楚。

---

## 3.3 四步语义对齐与执行层级定级（L0 / L1 / L2）

通过前面几道判断后，`_run_semantic_alignment` 会做两件事：

1. **调用 `semantic_funnel.execute_alignment_flow(user_input, config)`**：把口语化的业务描述映射成数据库能核对的查询条件（例如把疾病俗称映射为标准 ICD-10 编码、把“某市所有二级以上医院”通过图谱查出机构清单并侧载成临时表 `temp_table`），同时生成 `schema_hint` 传给下游。
2. **确定执行层级（`ExecutionTier`）**：结合 `classify_execution_plan`、`fast_router` 和 `plan_execution_hybrid`，决定本轮请求走哪条路径：
   - **L0 快速直通（`L0_FAST`）**：命中已知规则或前置快路，后续直接调算子；
   - **L1 常规单轨（`L1_SOLO_SQL`）**：进入标准 `PLANNER -> SQLEXEC -> CONSOLIDATOR -> REPORTER`；
   - **L2 异构多专家（`L2_MULTI_AGENT`）**：涉及跨表交叉核查或复杂多维分析时，路由给 `MULTI_AGENT_HUB` 协同子代理处理。

这三个枚举值定义在 `domains/hsa/multi_agent/contracts.py`，判定顺序见 `domains/hsa/multi_agent/tier_classifier.py`。

---

## 3.4 源码精读：`message_sanitizer.py` 与不同厂商模型的历史消息兼容

多个节点共用消息清洗功能，代码位于 `app/core/memory/message_sanitizer.py`。它的设计保持克制：**不导入任何医保或审计模块、纯函数无状态、可独立单测**。

### 1. 处理 Thinking 模型 400 报错：`sanitize_for_thinking_mode`

当历史消息要发给豆包等 Thinking Mode 模型时，不含 `tool_calls` 的普通 `AIMessage` 会因为缺少 `reasoning_content` 被拒。`sanitize_for_thinking_mode` 的做法是：**把纯分析型 `AIMessage` 改成带前缀标签的 `HumanMessage`，保留含 `tool_calls` 的 `AIMessage` 不动，以免破坏工具调用配对**：

```python
# 源码位置：app/core/memory/message_sanitizer.py
if is_ai:
    tool_calls = getattr(msg, "tool_calls", None) or []
    tc_in_kwargs = (getattr(msg, "additional_kwargs", {}) or {}).get("tool_calls", []) or []
    has_tool_calls = bool(tool_calls) or bool(tc_in_kwargs)

    if not has_tool_calls:
        content_str = str(getattr(msg, "content", "") or "").strip()
        if content_str:
            safe_messages.append(_HumanMessage(content=f"{ai_label_prefix} {content_str}"))
        continue  # 空内容 AIMessage 直接丢弃
```

### 2. 去噪与工具调用协议保护

除了模型兼容，在状态写入和调用模型前还有两层清洗：

- **`remove_noise(messages)`**：删除纯空白、纯标点/数字、测试类噪音词（`ping` / `ok` / `test`）和短于 3 字符的无效消息，但**放行 `ToolMessage` 与带 `tool_calls` 的 `AIMessage`**，避免破坏 OpenAI 工具调用的成对协议。
- **`tool_protocol_guard`**：包含 `ensure_tool_pairing`（修复落单的 `ToolMessage` 或未闭合的 `tool_calls`）、`compress_tool_content`（压缩过长的工具返回值）和 `prune_past_turn_tools`（清理历史旧轮次中不再需要的工具明细）。

---

## 3.5 动手实验：离线验证消息净化与指代消解

运行以下不调用大模型的单元测试，观察消息清洗与对齐逻辑如何处理边界样本：

```powershell
pytest tests/unit -k "sanitizer or aligner or coreference" -o "addopts="
```

建议对照阅读：

- `domains/hsa/agents/aligner_node_orchestrator.py`（159 行）
- `app/core/memory/message_sanitizer.py`（重点看前 160 行）

---

## 3.6 本章小结与思考题

`ALIGNER` 解析指代，区分是否需要查库，处理数据库不可用的情况，并清理上一轮的临时字段和不兼容的历史消息。

### 课后思考

1. 为什么 `sanitize_for_thinking_mode` 不能把**带有 `tool_calls` 的 `AIMessage`** 也改成 `HumanMessage`？如果这么做了，紧跟在后面的 `ToolMessage` 会触发什么 API 错误？
2. 如果用户连续发了 10 轮对话，每轮工具调用返回 3000 字的查询结果，为什么既要限制 `messages` 总条数（头 5 + 尾 25），又要做 `prune_past_turn_tools`？

---

下一章进入 **`PLANNER`（意图规划与审计原型路由）**，看系统怎样用三步规划流程减少不必要的 LLM 调用，并把必须调模型的规划输出限制在 600 Token 以内。

---

[返回学习路线](../README.md) · [经典场景与自测问题清单](../extra/classic-scenarios-and-questions.md)
