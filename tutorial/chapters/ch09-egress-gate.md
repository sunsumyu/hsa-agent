> 源码精读沿用旧编号。返回新主线 [第 11 章](../course/11.md)。示例使用合成数据，仅演示待核查线索。

# 第 9 章 出口单一通道（EgressGate）与内容安全边界

> **本章学习目标**
> 1. 理解为什么「前端折叠隐藏」或「靠正则敏感词脱敏」在多智能体流式系统里仍可能泄露内容。
> 2. 掌握按来源定级（`ContentClass`）与服务端受众确认（`Audience`）的设计思路。
> 3. 阅读 `app/api/egress/policy.py`（唯一策略表）与 `app/api/egress/gate.py`（唯一放行与渲染点）。
> 4. 理解 `gate.delivered_answer` 的历史记录写入规则，以及架构测试 `tests/unit/egress`。

---

## 9.1 为什么“前端隐藏”和“敏感词过滤”守不住边界？

一个多智能体系统在流式响应（SSE）时，内部会产生大量不同受众的数据：

- **给普通用户看的**：最终审计结论（`ANSWER`）、阶段进度提示（`PROGRESS`，如“正在核查指标口径...”）、会话标题（`TITLE`）、流结束信令（`CONTROL`）；
- **仅给管理员/开发者调试看的**：模型思考草稿（`REASONING`）、中间节点输出（`NODE_INTERMEDIATE`）、工具出入参和 SQL 追踪（`TOOL_IO`）、Token 耗时遥测（`TELEMETRY`）、诊断与错误详情（`DIAGNOSTIC`）。

很多团队早期会犯两个错误：

1. **后端全发、前端折叠**：把思考链和 SQL 全塞进 SSE 推给浏览器，只靠前端 CSS 折叠——普通用户按一下 `F12` 抓包，就能看到底层表结构、SQL 逻辑和 Prompt。
2. **在各个接口里各自写正则过滤**：今天新增一个节点或一个新的流式路由，开发者忘了调过滤函数，英文思考草稿和 `fqz_fymx_test` 表名就未经检查发给了客户，甚至被写进了历史会话数据库。

Argus-Agent 的做法是：**设立全站唯一的出站检查入口 `app/api/egress`（`EgressGate`）**，并写入 `AGENTS.md` 约束第 6 条：

> 发往客户端的任何内容必须以 `OutboundItem` 交 `EgressGate` 放行与渲染，不能出口包之外拼装协议帧、SSE 包或直接 `yield` 内部文本；**未登记的事件、节点、路由默认不出系统（Fail-Closed）**。

---

## 9.2 唯一策略表：`app/api/egress/policy.py`

整个系统的出站权限规则集中在 `app/api/egress/policy.py`。打开它，核心策略一目了然。

### 1. 受众矩阵：谁能看哪类内容

```python
# 源码位置：app/api/egress/policy.py
EGRESS_POLICY: Dict[Audience, FrozenSet[ContentClass]] = {
    Audience.END_USER: frozenset(
        {ContentClass.ANSWER, ContentClass.PROGRESS, ContentClass.TITLE, ContentClass.CONTROL}
    ),
    Audience.ADMIN: frozenset(ContentClass),  # 管理员调试视图：全量可见
}
```

**管理员身份的确认原则**：`Audience.ADMIN` 只能由服务端令牌（`ARGUS_ADMIN_TOKEN`）或本机直连确认，**不能信任客户端自报的请求头（如 `X-Role: admin`）**。具体解析在 `app/api/egress/audience.py`。

### 2. 事件类型 ↔ 允许承载的内容级别

如果有人在代码里给一段思考链贴上 `SSEEventType.STATUS` 的标签，试图混进普通用户的进度条，会被 `EVENT_ALLOWED_CLASSES` 拦截：

```python
# 源码位置：app/api/egress/policy.py
EVENT_ALLOWED_CLASSES: Dict[SSEEventType, FrozenSet[ContentClass]] = {
    SSEEventType.ENGINE: frozenset({ContentClass.DIAGNOSTIC}),
    SSEEventType.VERSION: frozenset({ContentClass.DIAGNOSTIC}),
    SSEEventType.STATUS: frozenset({ContentClass.PROGRESS}),
    SSEEventType.THOUGHT: frozenset({ContentClass.REASONING, ContentClass.NODE_INTERMEDIATE}),
    SSEEventType.MESSAGE: frozenset({ContentClass.ANSWER, ContentClass.DIAGNOSTIC}),
    SSEEventType.RESOURCE: frozenset({ContentClass.TELEMETRY}),
    SSEEventType.ACTION: frozenset({ContentClass.TOOL_IO}),
    SSEEventType.SESSION_TITLE: frozenset({ContentClass.TITLE}),
    SSEEventType.ERROR: frozenset({ContentClass.DIAGNOSTIC}),
    SSEEventType.DONE: frozenset({ContentClass.CONTROL}),
}
```

### 3. 交付节点白名单与整文门禁档位

- **`DELIVERABLE_NODES`**：共用模块默认使用空集合（`frozenset()`），由各业务域插件（如 `domains/hsa`、`domains/legal`）显式注册哪些节点属于“交付节点”；未登记节点的文本一律按 `NODE_INTERMEDIATE` 处理，不向普通用户展示。
- **`DEFAULT_ANSWER_PROFILE = AnswerProfile(True, True, True, True)`**：未登记的域一律套用最严格的整文门禁（拦截工具回显与草稿短语、脱敏下划线物理标识符、屏蔽 SQL 关键字、丢弃泄露库表元信息的句子）。

---

## 9.3 唯一放行与渲染点：`app/api/egress/gate.py`

每次 HTTP/SSE 请求都会创建一个独立的 `EgressGate` 实例，生命周期与本次响应一致：

```mermaid
flowchart TD
    PROD["业务协调器产出 OutboundItem\n（按来源标记 ContentClass + SSEEventType）"] --> VAL{"1. _validated()\n事件类型与内容级别是否合法匹配？"}
    VAL -->|不匹配| DROP1["拦截丢弃 + 记日志\nself.dropped['invalid'] += 1"]
    VAL -->|匹配| POL{"2. cls in EGRESS_POLICY[audience]？"}
    POL -->|放行| EMIT["3. _emit()\n渲染为 SSE / 带内帧 / 法律 JSON\n若为 ANSWER 则先过 pass_answer 整文门禁"]
    POL -->|拒绝| ALT{"是否 DIAGNOSTIC 且提供了 user_alt？"}
    ALT -->|是| SAFE["下发面向普通用户的安全替代提示\n（如“服务暂时不可用，请稍后重试”）"]
    ALT -->|否| DROP2["静默丢弃\nself.dropped[cls.value] += 1"]
    EMIT --> HIST["仅将通过门禁的 ANSWER 累计入 gate.delivered_answer\n作为历史持久化唯一数据源"]
```

`gate.py` 里保护历史会话库的两处实现：

1. **写入历史只认 `gate.delivered_answer`**：`EgressGate.pass_answer()` 只接受完整交付正文，清洗后再累加到 `self._delivered_answer`。思考链、工具参数和管理员专属内容不写入会话历史。
2. **读取时再做一次同样的过滤**：`history_messages_for_client()` 在返回历史会话接口时，只暴露 `human` 和 `ai` 轮次，并对 AI 正文再过一次幂等的 `filter_answer_text()`——既保证新记录正常通过，也兜底历史上可能存在的旧数据，防止历史接口成为绕过出口检查的路径。

---

## 9.4 用架构测试检查出口规则

靠文档提醒大家“新增事件记得去 `policy.py` 登记”，时间一长容易忘。Argus-Agent 在 `tests/unit/egress/` 下编写了一整套**架构守卫与泄露样本库单元测试**：

- 只要有人在代码里新增了 SSE 事件、带内标签、交付节点或 API 路由，但没在 `policy.py` 登记，守卫单测就会失败；
- 只要有人在 `app/api/egress` 包之外私自拼装协议帧（如 `[[[...]]]`）或直接 `yield` 内部文本，静态守卫测试也会拦截。

---

## 9.5 动手实验：跑通出口门禁守卫套件

直接运行下面这条不调用大模型的命令，看全套出口门禁放行矩阵、泄露样本库与路由分面守卫完成验收：

```powershell
pytest tests/unit/egress -o "addopts="
```

建议顺手打开 `app/api/egress/policy.py` 通读一遍（288 行），你会对“单一事实源 + 默认拒绝”的作用有直观了解。

---

## 9.6 本章小结与思考题

第 6 到第 9 章分别介绍了查询校验、失败处理、金额核算和出站内容检查：

- **第 6 章**：`SQLGuardian`（`sqlglot` AST 11 步流程）管住进数据库的门；
- **第 7 章**：`CRITIC` 受限核查报告流程 + `HumanGate` + `Checkpointer` 管住失败与高风险的门；
- **第 8 章**：`row_totals_extractor` + `report_renderer` 管住统计对账与法条引用的门；
- **第 9 章**：`EgressGate` 管住发往客户端的最后一扇门。

### 课后思考

1. 为什么 `EgressGate` 强调**「按来源定级（事件类型 + 节点角色）」**，而不是等文本生成完之后再靠大模型或正则去猜这段话像不像思考链？
2. 为什么 `pass_answer(text)` 的注释里严格规定「**只接受完整文本，不能传入流式片段（chunk）**」？如果把一个被切碎的单词（如 `"fqz_"` 和 `"fymx_test"` 分在两个 chunk 里）逐片送去过滤，会发生什么？

---

下一章介绍系统在什么条件下保存一条可复用的查询经验。

---

[返回学习路线](../README.md) · [经典场景与自测问题清单](../extra/classic-scenarios-and-questions.md)
