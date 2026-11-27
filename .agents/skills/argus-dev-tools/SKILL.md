---
name: argus-dev-tools
description: 在编写任何临时脚本、探测 ClickHouse 数据库、测试模型算力池、诊断 Neo4j 图谱或排查运行日志前必须查阅本技能，优先调用 tools/dev_toolkit.py 只读工具集。
---

# Argus 统一开发与诊断工具箱 (`tools/dev_toolkit.py`)

## 核心原则：查阅优先 (Check-Before-Write)

进行 ClickHouse 探库、模型连通性验证、Neo4j 诊断或日志排障时，一律直接调用 `tools/` 下统一工具（内置 UTF-8 清洗、只读 SQL 拦截与结果截断），不向 `scratch/` 或 `scripts/` 写入一次性探测脚本。

## CLI 统一入口（完整参数见 `--help`）

- 整合入口：`python tools/dev_toolkit.py <db|model|graph|log> <action> [args]`
- 独立别名：`db_tool.py` / `model_tool.py` / `graph_tool.py` / `log_tool.py`

| 域 | 常用子命令 | 用途 |
| :--- | :--- | :--- |
| **`db`** | `health` / `tables` / `desc <table>` / `count <table>` / `sample <table> -n 5` / `query "SELECT ..."` | ClickHouse 端口（8223/9002 等）检查、结构查看、限量采样与只读 SQL |
| **`model`** | `list` / `test <model_id>` / `test-tools <model_id>` | 查看算力池配置、测单轮推理延迟与 Tool Calling 兼容性 |
| **`graph`** | `health` / `stats` / `query "<Cypher>"` | Neo4j 连通性、节点/关系统计与只读 Cypher 查询 |
| **`log`** | `recent -n 50` / `errors [-k "<kw>"]` | 检索 `logs/` 最新日志及 ERROR/Traceback 异常 |

## Python 内部调用示例

```python
from tools.dev_toolkit import execute_sql, describe_db_table, test_model_call

rows = execute_sql("SELECT count(*) AS total FROM default.yb_fymx")
cols = describe_db_table("yb_fymx")
res = test_model_call("doubao-smart", prompt="1+1=?")
```

## 脚本边界与新增规范

- 运维、基准评测与语料构建的标准化脚本清单维护于 [`scripts/README.md`](file:///f:/chain/argus-agent/scripts/README.md)，编写新脚本前先查阅避免重复造轮子。
- 仅当现成工具无法满足复杂单次拟合时才允许暂存 `scratch/`，任务结束后必须清理或合并回 `tools/`。
