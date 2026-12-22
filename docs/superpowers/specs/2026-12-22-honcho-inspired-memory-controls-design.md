# Honcho 启发记忆控制设计（单向观察防回音室 + 双层刷新节流）

- **日期**：2026-12-22
- **状态**：Implemented（离线单测已通过）
- **来源参考**：[Hermes Agent Honcho Memory](https://hermesagent.com/docs/zh-Hans/user-guide/features/honcho)

## 1. 取舍边界

- **采纳**：
  1. **单向观察防回音室（对应 Honcho `ai.observeOthers = false`）**：禁止 AI/Agent 自身输出（`assistant`/`ai`/`agent`/`reporter`/`coder`/`critic`/`auditor`/`model_generated`/`self_reflection`）反向写入 `user_preference` 或 `feedback_rule`，避免报告正文自我强化污染用户画像。
  2. **双层上下文正交刷新节流**：将基础画像层（默认 `context_cadence=0`，会话内冻结保 Prefix Cache）与当前会话补充层（默认 `supplement_cadence=2`，硬限 `600` 字符）解耦，并支持 `recall_mode = "hybrid" | "context" | "tools"` 与冷/热启动布尔标记 `is_warm`。
- **不采纳**：
  - 不接入外部 Honcho 云端 API（数据出域风险 + 额外延迟与成本）。
  - 不将事后心理侧写结论混入审计证据/法条记忆。

## 2. 落地模块

- [app/core/memory/admission_guard.py](../../../app/core/memory/admission_guard.py)：新增 `USER_PROFILE_CATEGORIES`、`AGENT_SELF_SOURCES` 及 `AGENT_SELF_OBSERVATION_BLOCKED` 确定性拦截。
- [app/core/memory/layered_context.py](../../../app/core/memory/layered_context.py)：新增 `LayeredContextConfig` 与 `LayeredContextAssembler`（纯内存、有界会话缓存、零外部依赖）。
- [tests/unit/core/test_honcho_inspired_memory_controls.py](../../../tests/unit/core/test_honcho_inspired_memory_controls.py)：覆盖防回音室、冷/热启动切换、正交节流、预算截断、`tools` 模式静默及会话失效清理。
