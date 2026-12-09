# HSA Agent 架构优化方案 V2（基于正常版本对比）

**架构师**: Claude
**版本**: V2.0
**日期**: 2026-06-19

---

## 一、正常版本对比分析

### 1.1 关键差异总结

| 模块 | 正常版本 (45b2665, 5月19日) | 当前版本 | 根因 |
|------|---------------------------|----------|------|
| **证据链提取** | 无条件收集所有数据 | 基于 `is_probe` 排除数据 | 6月8日引入排除逻辑，但判断有误 |
| **ProbeGuard** | 不存在 | 规则 4 过于激进 | 核心查询（无 JOIN、长度 < 500）被误判 |
| **报告解析** | datetime repr 问题存在 | 同样存在 | 两版本一致，但一直未修复 |

### 1.2 正常版本的设计哲学

```python
# 正常版本的证据链提取（简单、直接、无判断）
if isinstance(parsed_res, dict):
    if "data" in parsed_res and parsed_res["data"]:
        raw_data_list.append(str(parsed_res["data"]))  # ← 无条件收集
```

**核心原则**：
1. **数据优先**：所有数据无条件收集，不做判断
2. **简单可靠**：无 ProbeGuard 判断逻辑
3. **确定性渲染**：report_renderer 用确定性代码处理数据

---

## 二、优化策略：短期修复 + 长期架构

### 2.1 短期修复（参考正常版本，快速止血）

**目标**：立即修复数据丢失问题，恢复正常版本的行为。

| 修复项 | 动作 | 参考 | 优先级 |
|--------|------|------|--------|
| ProbeGuard 规则 4 | **删除或放宽**：增加 WHERE + ORDER BY + LIMIT 组合的豁免 | 正常版本无此规则 | P0 |
| 证据链排除逻辑 | **恢复无条件收集**：删除 `is_probe` 判断 | 正常版本无条件收集 | P0 |
| datetime 解析 | **增加预处理**：替换 datetime repr 为 ISO 格式 | V211.0 已部分修复 | P1 |
| PROBE_INTERCEPT | **删除或降级为警告**：不再拦截前置探针 | 正常版本无拦截 | P1 |

### 2.2 长期架构（基于 V1 方案，优先级调整）

**目标**：引入强契约，防止未来再次引入类似问题。

| 架构层 | 优先级调整 | 原因 |
|--------|-----------|------|
| 数据契约层 | P0（最高） | 最直接防止数据丢失 |
| AST SQL 引擎 | P1 | 替代 ProbeGuard，语义级判断 |
| 完整性审计层 | P2 | 增加校验，但短期修复已解决主要问题 |
| 报告重构 | P2 | datetime 预处理已能解决解析问题 |

---

## 三、短期修复方案（详细）

### 3.1 ProbeGuard 规则修复

**问题代码** (当前版本):

```python
# 规则 4：过于激进
if "JOIN" not in sql_upper and len(sql) < 500:
    if not ("HAVING" in sql_upper or "WINDOW" in sql_upper or "OVER" in sql_upper):
        if "GEND" not in sql_upper:
            return True  # ← 误判核心查询
```

**修复方案 A（保守）**：参考正常版本，**删除规则 4 和 5**

```python
def _is_probe_query(self, sql: str) -> bool:
    if not sql: return True
    sql_upper = sql.upper().strip()

    # 白名单豁免：统计分析 SQL 直接放行
    if any(kw in sql_upper for kw in ANALYSIS_WHITELIST):
        return False

    # 1. 元数据探测 (SHOW/DESC/EXPLAIN)
    if any(sql_upper.startswith(x) for x in ["SHOW ", "DESC ", "DESCRIBE ", "EXPLAIN "]):
        return True

    # 2. 简单计数探测 (无 GROUP BY 的 COUNT(*))
    if "JOIN" not in sql_upper and "GROUP BY" not in sql_upper:
        if "COUNT(*)" in sql_upper or "MIN(SETL_TIME)" in sql_upper:
            return True

    # 3. 字典 DISTINCT 探测
    if "DISTINCT" in sql_upper and "JOIN" not in sql_upper:
        if any(x in sql_upper for x in ["HILIST_NAME", "MED_TYPE", "DISE_NAME"]):
            return True

    # 删除规则 4 和 5！所有其他查询默认为核心业务查询
    return False  # ← 默认放行
```

**修复方案 B（激进）**：**完全删除 ProbeGuard**

```python
# 恢复正常版本行为：不做任何探针判断
def _process_tool_results(self, results, state):
    ...
    if isinstance(parsed_res, dict):
        # 无条件收集所有数据
        if "data" in parsed_res and parsed_res["data"]:
            raw_data_list.append(str(parsed_res["data"]))
```

### 3.2 证据链提取修复

**问题代码** (当前版本):

```python
# 基于 is_probe 排除数据
sql_logic = parsed_res.get("sql_logic", "")
is_probe = sql_logic and self._is_probe_query(sql_logic)

if not is_probe:
    if "data" in parsed_res and parsed_res["data"]:
        raw_data_list.append(str(parsed_res["data"]))
```

**修复方案**：恢复正常版本的无条件收集

```python
# 恢复正常版本行为
if isinstance(parsed_res, dict):
    # 无条件收集，不做判断
    if "data" in parsed_res and parsed_res["data"]:
        raw_data_list.append(str(parsed_res["data"]))
    elif "records_sample" in parsed_res:
        raw_data_list.append(str(parsed_res["records_sample"]))
    elif "raw_evidence" in parsed_res:
        raw_data_list.append(str(parsed_res["raw_evidence"]))
```

### 3.3 datetime 解析修复

**问题**：datetime repr 如 `datetime.datetime(2024, 3, 15, 12, 7, 45)` 无法被 `ast.literal_eval` 解析。

**修复方案**：增加预处理替换

```python
def clean_and_parse_raw_data(self, raw_data_str: Any) -> List[Dict[str, Any]]:
    import re

    # 1. 物理去污
    clean_data = re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]', '', str(raw_data_str))

    # 2. datetime repr 替换（V211.0 已实现，确保完整）
    def _convert_datetime_repr(match):
        args = match.groups()
        if len(args) >= 6:
            return f'"{args[0]}-{args[1].zfill(2)}-{args[2].zfill(2)} {args[3].zfill(2)}:{args[4].zfill(2)}:{args[5].zfill(2)}"'
        elif len(args) >= 3:
            return f'"{args[0]}-{args[1].zfill(2)}-{args[2].zfill(2)}"'
        return match.group(0)

    clean_data = re.sub(
        r'datetime\.datetime\((\d+),\s*(\d+),\s*(\d+)(?:,\s*(\d+),\s*(\d+),\s*(\d+))?\)',
        _convert_datetime_repr, clean_data
    )

    # 3. 继续原有解析逻辑
    ...
```

### 3.4 PROBE_INTERCEPT 删除

**问题代码** (当前版本):

```python
# 拦截前置探针 SQL
if tc["name"] == "execute_audit_sql" and not has_run_core:
    sql_arg = args.get("sql", "")
    if self._is_probe_query(sql_arg):
        logger.warning(f"🚨 [PROBE_INTERCEPT] 物理算力引擎拦截了前置探针 SQL: {sql_arg}")
        return tc, {"status": "ERROR", "error_message": "..."}
```

**修复方案**：删除拦截逻辑，恢复正常版本行为

```python
# 删除 PROBE_INTERCEPT 逻辑
# 正常版本：不拦截任何 SQL，让 LLM 自由探索
async def _invoke_tools_parallel(self, tool_calls, tools, state):
    async def _single_call(tc):
        t_instance = next((t for t in tools if t.name == tc["name"]), None)
        if not t_instance:
            return tc, {"status": "ERROR", "error_message": f"Unknown tool: {tc['name']}"}
        try:
            res = await t_instance.ainvoke(tc["args"])
            return tc, res
        except Exception as e:
            return tc, {"status": "ERROR", "error_message": str(e)}

    tasks = [_single_call(tc) for tc in tool_calls]
    return await asyncio.gather(*tasks)
```

---

## 四、长期架构方案（基于 V1，精简版）

### 4.1 数据契约层（最小化实现）

**目标**：引入强类型，防止数据在传递中丢失。

```python
# contracts/data_contract.py（最小化版本）

from pydantic import BaseModel, Field
from typing import List, Dict, Any, Optional
from enum import Enum

class QueryResult(BaseModel):
    """最小化数据契约"""
    query_id: str
    raw_records: List[Dict[str, Any]] = Field(default_factory=list)
    affected_rows: int = Field(ge=0)
    sql: str
    has_data: bool = Field(default=True)

    def is_empty(self) -> bool:
        return self.affected_rows == 0

class AuditEvidence(BaseModel):
    """证据链契约"""
    query_results: List[QueryResult] = Field(default_factory=list)
    total_rows: int = Field(ge=0)
    data_hash: str  # 用于完整性校验

    @classmethod
    def from_raw_data(cls, raw_data_list: List[str], sql_history: List[str]) -> "AuditEvidence":
        """从原始数据字符串构建"""
        total_rows = 0
        query_results = []
        for i, (raw, sql) in enumerate(zip(raw_data_list, sql_history)):
            # 简单解析
            records = cls._parse_raw_string(raw)
            qr = QueryResult(
                query_id=f"qry_{i}",
                raw_records=records,
                affected_rows=len(records),
                sql=sql
            )
            query_results.append(qr)
            total_rows += len(records)
        return cls(
            query_results=query_results,
            total_rows=total_rows,
            data_hash=cls._compute_hash(raw_data_list)
        )
```

### 4.2 数据完整性日志（最小化实现）

**目标**：记录数据流转，便于追踪丢失。

```python
# auditor/data_logger.py（最小化版本）

from loguru import logger

class DataFlowLogger:
    """数据流日志记录器"""

    @staticmethod
    def log_query_result(query_id: str, rows: int, sql: str):
        logger.info(f"[DataFlow] 查询 {query_id} 返回 {rows} 行，SQL: {sql[:100]}...")

    @staticmethod
    def log_evidence_collection(raw_data_count: int, total_rows: int):
        logger.info(f"[DataFlow] 收集 {raw_data_count} 组数据，共 {total_rows} 行")

    @staticmethod
    def log_render_input(rows: int, hash: str):
        logger.info(f"[DataFlow] 报告渲染输入: {rows} 行，哈希: {hash}")

    @staticmethod
    def log_render_output(findings: int, report_hash: str):
        logger.info(f"[DataFlow] 报告渲染输出: {findings} 条发现，哈希: {report_hash}")

    @staticmethod
    def warn_data_loss(expected: int, actual: int):
        logger.warning(f"[DataFlow] 数据丢失警告: 期望 {expected} 行，实际 {actual} 行")
```

---

## 五、实施路线图（精简版）

| 阶段 | 目标 | 周期 | 关键动作 |
|------|------|------|----------|
| **Phase 1: 立即修复** | 恢复正常版本行为 | 1 天 | 删除 ProbeGuard 规则 4/5、恢复无条件收集、删除 PROBE_INTERCEPT |
| **Phase 2: datetime 修复** | 解决解析崩溃 | 1 天 | 增加 datetime repr 替换预处理 |
| **Phase 3: 数据契约** | 防止未来丢失 | 3 天 | 引入 QueryResult/Evidence 契约、修改 coder_agent 返回契约 |
| **Phase 4: 数据流日志** | 增强追踪能力 | 2 天 | 在关键节点添加 DataFlowLogger |

---

## 六、验收标准

| 标准 | 验证方法 | 目标 |
|------|----------|------|
| 数据不丢失 | 对比 QueryResult.affected_rows 与 AuditReport.findings 数量 | 100% 一致 |
| ProbeGuard 不误判 | 核心业务 SQL（有 WHERE + ORDER BY + LIMIT）始终放行 | 无误判 |
| report_renderer 不崩溃 | datetime 数据能正常解析 | 解析成功率 100% |
| 日志可追踪 | DataFlowLogger 记录完整数据流 | 可追溯每一步 |

---

## 七、关键改动清单

| 文件 | 改动 | 参考版本 |
|------|------|----------|
| `app/skills/probe_guard.py` | 删除规则 4/5 或完全删除 | 45b2665 无此模块 |
| `app/agents/coder_agent.py` | 恢复无条件收集证据链 | 45b2665 `_process_tool_results` |
| `app/agents/coder_agent.py` | 删除 PROBE_INTERCEPT 拦截 | 45b2665 无拦截 |
| `app/reporting/report_renderer.py` | 增加 datetime repr 替换 | V211.0 已实现，确保完整 |
| `contracts/data_contract.py` | 新增最小化数据契约 | 新文件 |
| `auditor/data_logger.py` | 新增数据流日志 | 新文件 |

---

**架构师签名**: Claude
**审核状态**: 待评审