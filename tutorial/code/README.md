# 配套可运行独立脚本（`tutorial/code/`）

本目录提供 4 个独立的 Python 脚本，用于配合源码精读演示核心机制。脚本不调用大模型，也不需要启动数据库或配置密钥，运行后打印执行步骤并用内置断言检查结果。

| 脚本文件 | 对应源码精读 | 演示内容 | 运行命令 |
| :--- | :---: | :--- | :--- |
| `ch02_langgraph_routing.py` | [第 2 章（旧编号）](../chapters/ch02-architecture-and-langgraph.md) | 固定流程主干与条件路由、`MAX_RETRIES=1`、`MAX_TOOL_STEPS=5`，以及取证完成后直接进入 `CONSOLIDATOR` | `python tutorial/code/ch02_langgraph_routing.py` |
| `ch06_sqlglot_ast_gate.py` | [第 6 章（旧编号）](../chapters/ch06-neuro-symbolic-ast-gate.md) | 用 `sqlglot` AST 拦截 DDL/DML、白名单外的虚构表名和恒假互斥条件，并按 `aaa027` 注入租户条件 | `python tutorial/code/ch06_sqlglot_ast_gate.py` |
| `ch08_deterministic_reconciliation.py` | [第 8 章（旧编号）](../chapters/ch08-deterministic-reconciliation.md) | 剥离 `UNION ALL` 汇总尾行避免重复计数，排除 `cnt` 字段，演示五章节报告的数据与风险等级 | `python tutorial/code/ch08_deterministic_reconciliation.py` |
| `ch09_egress_gate.py` | [第 9 章（旧编号）](../chapters/ch09-egress-gate.md) | `EgressGate` 单一出口、按受众放行、历史记录只认 `delivered_answer` | `python tutorial/code/ch09_egress_gate.py` |

> 在仓库根目录一次性运行 4 个脚本：
> ```powershell
> Get-ChildItem tutorial\code\ch*.py | ForEach-Object { Write-Host "`n=== $($_.Name) ===" -ForegroundColor Cyan; python $_.FullName }
> ```

这些脚本沿用旧编号；主线课程中的对应内容见[第 4 章](../course/04.md)、[第 8 章](../course/08.md)、[第 10 章](../course/10.md)与[第 11 章](../course/11.md)。

---

[返回学习路线](../README.md) · [经典场景与自测问题清单](../extra/classic-scenarios-and-questions.md)
