> 源码精读沿用旧编号。返回新主线 [第 9 章](../course/09.md)。示例使用合成数据，仅演示待核查线索。

# 第 7 章 诊断与纠错（CRITIC）与人工审批挂起

> **本章学习目标**
> 1. 理解为什么无限制地反复重试在生产环境会导致延迟上升、错误放大和循环。
> 2. 阅读 `domains/hsa/agents/reflection_agent.py`，掌握重试耗尽时输出受限核查报告、记录失败案例与限制纠错上下文长度的做法。
> 3. 掌握 `HumanGate`（图内中断审批 + HTTP 一次性确认令牌）怎样把高风险决策交给人工审批员。
> 4. 阅读 `app/core/checkpointer.py`，了解 SQLite / Postgres / Memory 三种检查点后端及对应的三个生产问题。

---

## 7.1 诊断错误、限制重试并报告未完成

纠错循环通常包含三个动作：执行、诊断错误、再次尝试。持续重试会增加延迟，也可能反复生成同样的错误。

Argus-Agent 对诊断与纠错做了两重约束：

1. **外层图路由限制重试次数**：第 2 章看过 `graph_route_coordinator.py` 里的 `MAX_RETRIES = min(settings.max_agent_retries, 1)`，它会根据错误语义判断应该返回 `PLANNER`（方法论错）还是返回 `SQLEXEC`（SQL 错）。
2. **内层纠错模块**：打开 `domains/hsa/agents/reflection_agent.py`，它由三个职责清晰的类组成：
   - `ReflectionDiagnosticPolicy`：判断是否触发**受限核查报告流程**，触发时记录失败事件；
   - `ReflectionPromptAssembler`：截断传给 Critic 的上下文（`max_raw_data_chars=1000`、`max_context_messages=2`），避免把大量报错日志和宽表结果都塞进反思模型；
   - `AuditReflectionAgent`：对外入口 `reflect(state, config)`。

### 源码精读：如何结束重试并记录失败案例

当重试耗尽时，系统不会抛出 500 崩溃，也不会假装查到了数据，而是进入 `ReflectionDiagnosticPolicy` 的受限核查报告流程：

```python
# 源码位置：domains/hsa/agents/reflection_agent.py
class ReflectionDiagnosticPolicy:
    DEFAULT_ESCAPE_HATCH_PROMPT = (
        "⚠️ [系统提示：已进入降级报告模式]\n"
        "经过多次尝试，系统未能取得有效核查结果。\n"
        "请直接输出「受限核查报告」：仅客观说明本次核查未完成且不代表合规，"
        "严禁向用户暴露内部 SQL、表结构、错误堆栈或风控拦截细节。"
    )

    def generate_escape_hatch_message(self, ..., question: str = "", ...) -> AIMessage:
        content = custom_prompt or self.DEFAULT_ESCAPE_HATCH_PROMPT
        if question:
            from app.core.evaluation.badcase_collector import badcase_collector
            badcase_collector.record(
                "ESCAPE_HATCH_TRIGGERED",
                question,
                session_id=session_id,
                trace_id=trace_id,
                sql=sql,
                detail="Reflection retries exhausted; escape hatch triggered",
            )
        return AIMessage(content=content)
```

这里有两点值得注意：

- **如实说明且不泄露内部细节**：明确告诉用户“本次核查未完成，**不代表合规**”，同时禁止暴露内部 SQL、表结构或堆栈；
- **失败时保存评测样本**：生成受限核查报告时，代码会把已有的原问题和失败 SQL 写入 `badcase_collector`，供后续复核并选入回归评测。

---

## 7.2 高风险人机协同：`HumanGate`

并不是所有动作都可以让 Agent 自动完成。当审计任务命中高风险策略（例如涉及高金额、敏感机构或触发高危操作门控）时，`route_sqlexec_post` 会把状态机导向 **`HUMAN_APPROVAL`** 节点挂起，等待人类审计员确认。

打开 `app/core/governance/human_gate.py`，Argus-Agent 把人工审批拆成两条通道：

```mermaid
flowchart LR
    G["LangGraph 命中高风险门控"] --> INT["通道 1：图内 interrupt 挂起\n保存 ApprovalPromptPayload 至 Checkpointer"]
    INT --> UI["前端/任务池展示风险摘要\n（min_role 最低审批角色 + 过期时间）"]
    UI --> API["通道 2：HTTP 两步确认\n生成一次性 ConfirmTokenRecord（绑定 user_id + payload_hash）"]
    API -->|同意（approve / 通过 / 放行）| RESUME["恢复图状态继续执行"]
    API -->|拒绝（reject / 驳回 / 取消）| ABORT["终止高危操作并写入审计日志"]
```

这套流程处理了三个容易被忽略的安全问题：

1. **角色职级校验（`_ROLE_RANK`）**：区分 `junior (1)`、`senior (2)`、`admin (3)`，低权限人员不能替高权限人员批准高风险操作；
2. **防篡改的一次性确认令牌（`ConfirmTokenRecord`）**：绑定 `token_id`、`action_id`、`user_id`、`payload_hash` 与 `expires_at`，防止重放攻击，也防止“审批时看到的摘要和实际执行的参数不一致”；
3. **完整审计记录（`_safe_record_human_gate`）**：无论批准、拒绝还是超时，都写入 `audit_trail`，满足政务与金融场景的事后追责要求。

---

## 7.3 挂起后怎么恢复：三种 `Checkpointer` 后端与三个生产问题

要让 LangGraph 支持“今天挂起、明天审批员点通过后从断点继续恢复”，靠的是 **Checkpointer（状态检查点持久化层）**。

打开 `app/core/checkpointer.py`，它通过环境变量 `CHECKPOINTER_BACKEND` 统一抽象了三种后端：

- `sqlite`（默认）：本地/私有化单机部署，持久化到 `audit_checkpoints.db`；
- `postgres`：企业多副本集群部署，使用 `AsyncPostgresSaver`；
- `memory`：无状态单元测试专用（`MemorySaver`）。

文件注释还写明了团队在生产环境遇到过并已封装成代码守卫的三个问题：

| 生产问题 | 错误做法的后果 | `checkpointer.py` 的处理 |
| :--- | :--- | :--- |
| **问题 1：单连接复用** | 并发请求共享一条 Postgres 连接导致协议错乱或卡死 | 在 FastAPI `lifespan` 启动时一次性创建 `AsyncConnectionPool` 连接池 |
| **问题 2：事务锁等待** | 默认事务模式 + 预编译语句在并发写入 checkpoint 时引发死锁 | 强制注入 `autocommit=True`、`prepare_threshold=0`、`row_factory=dict_row` |
| **问题 3：不可序列化对象混入 State** | 往 `AuditState` 里塞了数据库连接、套接字或复杂实例，提交 Superstep 时直接崩溃 | 提供预检守卫 `assert_state_serializable(state)`，用 `JsonPlusSerializer().dumps_typed()` 提前校验 |

`assert_state_serializable` 的实现很短，但很实用：

```python
# 源码位置：app/core/checkpointer.py
def assert_state_serializable(state: Any) -> Tuple[bool, Optional[str]]:
    from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
    serializer = JsonPlusSerializer()
    try:
        serializer.dumps_typed(state)
        return True, None
    except Exception as exc:
        err_msg = f"State 包含不可序列化对象: {type(exc).__name__} - {str(exc)}"
        logger.error(f"[StateGuard] 序列化校验失败: {err_msg}")
        return False, err_msg
```

---

## 7.4 动手实验：离线验证反思策略、人机门控与 Checkpointer

运行以下不调用大模型的单测，验证重试耗尽后的报告流程、审批令牌与检查点序列化守卫：

```powershell
pytest tests/unit -k "reflection or human_gate or checkpointer" -o "addopts="
```

---

## 7.5 本章小结与思考题

一个可靠的 Agent，**失败时的表现比成功时更能体现工程水平**：

- 可恢复的偏差，通过 `CRITIC` 诊断后返回对应节点（最多 1 次）；
- 无法恢复时，生成受限核查报告，并记录失败案例供后续评测；
- 高风险决策，通过 `HumanGate` + `Checkpointer` 挂起、验权确认后再恢复执行。

### 课后思考

1. 为什么 `ReflectionDiagnosticPolicy` 的受限核查报告提示词要特别强调「**仅客观说明本次核查未完成且不代表合规**」？如果只说“未查到违规数据”，会给医保稽核带来什么业务风险？
2. 在多副本（Kubernetes 多 Pod）部署下，为什么不能继续使用默认的 `SQLite` Checkpointer，而必须切换到 `Postgres` 后端？

---

下一章讲如何从查询结果核算笔数和金额，以及如何核验报告引用的法条。

---

[返回学习路线](../README.md) · [经典场景与自测问题清单](../extra/classic-scenarios-and-questions.md)
