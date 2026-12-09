# HSA Agent 企业级架构重构方案

**架构师**: Claude
**版本**: V1.0
**日期**: 2026-06-18

---

## 一、当前架构诊断

### 1.1 核心问题根因

| 问题表现 | 架构根因 | 影响层级 |
|----------|----------|----------|
| ProbeGuard 误判核心查询 | **规则引擎退化**：关键词匹配替代语义判断，GROUP BY 成为唯一"业务查询"标识 | 数据采集层 |
| report_renderer 解析崩溃 | **数据契约缺失**：节点间靠字符串传递数据，无强类型定义，解析依赖 regex + ast.literal_eval | 数据转换层 |
| LIMIT 100 添加到子查询 | **AST 理解缺失**：字符串级 SQL 操作，不理解嵌套结构 | 安全治理层 |
| P95 阈值计算偏差 | **流水线割裂**：统计探测与业务查询分离执行，中间状态无校验 | 语义对齐层 |
| 经验固化失败 | **组件耦合**：experience_manager 调用不可用组件，无降级机制 | 记忆持久层 |

### 1.2 架构腐化诊断

```
                    ┌─────────────────────────────────────────────────────────────┐
                    │                     当前架构问题树                           │
                    └─────────────────────────────────────────────────────────────┘
                                            │
            ┌───────────────────────────────┼───────────────────────────────┐
            │                               │                               │
    ┌───────▼───────┐               ┌───────▼───────┐               ┌───────▼───────┐
    │  数据契约缺失  │               │  流水线割裂   │               │  安全层退化   │
    │               │               │               │               │               │
    │ • 字符串传递  │               │ • 节点独立处理│               │ • 关键词判断 │
    │ • 无类型定义  │               │ • 无中间校验 │               │ • 无AST理解  │
    │ • 解析脆弱    │               │ • 状态丢失   │               │ • 规则冲突   │
    └───────┬───────┘               └───────┬───────┘               └───────┬───────┘
            │                               │                               │
            └───────────────────────────────┼───────────────────────────────┘
                                            │
                    ┌───────────────────────▼───────────────────────┐
                    │              统一根因：缺乏"管道抽象"           │
                    │                                               │
                    │  数据从 CK → State → Renderer → User          │
                    │  每个节点各自处理，无统一输入输出契约           │
                    │  导致数据丢失、误判、解析失败连锁反应          │
                    └───────────────────────────────────────────────┘
```

---

## 二、企业级重构目标

### 2.1 核心目标

**一句话定义**：构建"强契约数据管道"，确保数据从 ClickHouse 查出后，经过任何数量的节点处理，**完整无损**地到达用户。

### 2.2 架构原则

| 原则 | 定义 | 优先级 |
|------|------|--------|
| **数据完整性优先** | 管道任何环节不得丢弃数据，必须有显式降级路径 | P0 |
| **强类型契约** | 每个节点的输入/输出必须有 Pydantic 模型定义 | P0 |
| **AST 级操作** | SQL 相关操作必须基于 AST，禁止字符串级操作 | P1 |
| **流水线一体化** | 统计探测 + 业务查询必须一体化执行 | P1 |
| **可观测性** | 每个节点必须有数据完整性审计日志 | P1 |

---

## 三、重构架构设计

### 3.1 新架构全景图

```
┌─────────────────────────────────────────────────────────────────────────────────────┐
│                              HSA Agent V5.0 企业级架构                              │
└─────────────────────────────────────────────────────────────────────────────────────┘

                              ┌─────────────────┐
                              │    USER INPUT   │
                              │  (AuditRequest) │
                              └────────────┬────┘
                                           │
                    ┌──────────────────────▼──────────────────────┐
                    │                  PLANNER                     │
                    │  ┌─────────────────────────────────────┐    │
                    │  │ 输入: AuditRequest (Pydantic)       │    │
                    │  │ 输出: AuditPlan (Pydantic)          │    │
                    │  │ 契约: plan_id, route, strategy       │    │
                    │  └─────────────────────────────────────┘    │
                    └──────────────────────┬──────────────────────┘
                                           │
                    ┌──────────────────────▼──────────────────────┐
                    │                  ALIGNER                     │
                    │  ┌─────────────────────────────────────┐    │
                    │  │ 输入: AuditPlan                     │    │
                    │  │ 输出: AlignedIntent (Pydantic)      │    │
                    │  │ 契约: rewritten_q, baseline_sql,    │    │
                    │  │       statistical_strategy          │    │
                    │  └─────────────────────────────────────┘    │
                    └──────────────────────┬──────────────────────┘
                                           │
        ┌──────────────────────────────────▼──────────────────────────────────┐
        │                         SQL EXECUTION ENGINE                         │
        │  ┌───────────────────────────────────────────────────────────────┐  │
        │  │                    AST-Based SQL Builder                       │  │
        │  │  ┌─────────────┐   ┌─────────────┐   ┌─────────────────────┐  │  │
        │  │  │ BaselineGen │ → │ QueryBuilder│ → │ ASTTransformer      │  │  │
        │  │  │ (P95/P99)   │   │ (业务SQL)   │   │ (LIMIT/安全/方言)   │  │  │
        │  │  └─────────────┘   └─────────────┘   └─────────────────────┘  │  │
        │  └───────────────────────────────────────────────────────────────┘  │
        │                                │                                    │
        │  ┌───────────────────────────────────────────────────────────────┐  │
        │  │                   ClickHouse Executor                          │  │
        │  │  输入: SQLQueryAST (sqlglot AST Node)                         │  │
        │  │  输出: QueryResult (Pydantic)                                 │  │
        │  │  契约:                                                       │  │
        │  │    • raw_records: List[Dict]                                 │  │
        │  │    • affected_rows: int                                      │  │
        │  │    • query_type: QueryType (PROBE/CORE/STATS)               │  │
        │  │    • execution_time_ms: float                                │  │
        │  │    • data_hash: str (完整性校验)                             │  │
        │  └───────────────────────────────────────────────────────────────┘  │
        │                                │                                    │
        └───────────────────────────────┬────────────────────────────────────┘
                                        │
        ┌───────────────────────────────▼────────────────────────────────────┐
        │                    DATA INTEGRITY AUDITOR                           │
        │  ┌───────────────────────────────────────────────────────────────┐  │
        │  │  功能：                                                       │  │
        │  │    • 校验 QueryResult.data_hash 与传递链一致性               │  │
        │  │    • 检测数据丢失（行数突变、字段丢失）                       │  │
        │  │    • 标记 query_type (PROBE/CORE/STATS)                       │  │
        │  │    • 生成 DataTrace (数据血缘追踪)                            │  │
        │  │                                                               │  │
        │  │  输入: QueryResult                                           │  │
        │  │  输出: AuditedData (Pydantic)                                │  │
        │  │  契约:                                                       │  │
        │  │    • verified_records: List[Dict]                            │  │
        │  │    • integrity_score: float (0-1)                            │  │
        │  │    • data_trace: DataTrace                                   │  │
        │  │    • warnings: List[str]                                     │  │
        │  └───────────────────────────────────────────────────────────────┘  │
        │                                │                                    │
        └───────────────────────────────┬────────────────────────────────────┘
                                        │
        ┌───────────────────────────────▼────────────────────────────────────┐
        │                        REPORT RENDERER                              │
        │  ┌───────────────────────────────────────────────────────────────┐  │
        │  │  功能：                                                       │  │
        │  │    • 基于 AuditedData（强类型）生成报告                       │  │
        │  │    • 无需 regex/ast.literal_eval 解析                         │  │
        │  │    • 数据丢失时自动降级（部分报告 + 警告）                     │  │
        │  │                                                               │  │
        │  │  输入: AuditedData                                           │  │
        │  │  输出: AuditReport (Pydantic)                                │  │
        │  │  契约:                                                       │  │
        │  │    • findings: List[Finding]                                 │  │
        │  │    • evidence_chain: List[Evidence]                          │  │
        │  │    • integrity_report: IntegrityReport                       │  │
        │  │    • report_hash: str                                        │  │
        │  └───────────────────────────────────────────────────────────────┘  │
        │                                │                                    │
        └───────────────────────────────┬────────────────────────────────────┘
                                        │
                              ┌─────────▼─────────┐
                              │    USER OUTPUT    │
                              │   (AuditReport)   │
                              └───────────────────┘
```

### 3.2 核心组件设计

#### 3.2.1 数据契约层 (Data Contract Layer)

**设计目标**：所有节点间的数据传递必须通过 Pydantic 模型，禁止原始字符串传递。

```python
# contracts/query_contract.py

from pydantic import BaseModel, Field, validator
from typing import List, Dict, Optional, Literal
from datetime import datetime
import hashlib
import json

class QueryType(str):
    """SQL 查询类型枚举"""
    PROBE = "probe"       # 探针查询（边界探测、元数据）
    CORE = "core"         # 核心业务查询（高风险 case）
    STATS = "stats"       # 统计分析查询（P95/P99 基线）
    AGGREGATE = "aggregate"  # 聚合查询（频次统计）

class QueryResult(BaseModel):
    """ClickHouse 执行结果契约"""
    query_id: str = Field(..., description="查询唯一标识")
    sql_ast_hash: str = Field(..., description="SQL AST 哈希，用于追踪")
    query_type: QueryType = Field(..., description="查询类型")

    # 数据本体
    raw_records: List[Dict[str, Any]] = Field(default_factory=list)
    affected_rows: int = Field(ge=0, description="实际影响行数")
    columns: List[str] = Field(default_factory=list)

    # 执行元数据
    execution_time_ms: float = Field(ge=0)
    db_type: Literal["ClickHouse", "MySQL"] = "ClickHouse"

    # 数据完整性
    data_hash: str = Field(..., description="数据内容哈希，用于完整性校验")

    @validator('data_hash', always=True)
    def compute_data_hash(cls, v, values):
        """自动计算数据哈希"""
        records = values.get('raw_records', [])
        content = json.dumps(records, sort_keys=True, default=str)
        return hashlib.sha256(content.encode()).hexdigest()[:16]

    def is_empty(self) -> bool:
        return self.affected_rows == 0

    def is_high_volume(self) -> bool:
        return self.affected_rows > 10000

class AuditedData(BaseModel):
    """数据完整性审计后的数据契约"""
    query_result: QueryResult

    # 审计结果
    integrity_score: float = Field(ge=0, le=1, description="完整性得分")
    data_trace: List[str] = Field(default_factory=list, description="数据血缘追踪")
    warnings: List[str] = Field(default_factory=list)

    # 标记
    is_probe: bool = Field(default=False, description="是否为探针数据")
    is_core: bool = Field(default=False, description="是否为核心业务数据")

    @validator('is_core', always=True)
    def mark_query_type(cls, v, values):
        qr = values.get('query_result')
        return qr.query_type == QueryType.CORE

class Finding(BaseModel):
    """审计发现契约"""
    finding_id: str
    finding_type: str  # HIGH_VALUE, HIGH_FREQ, ANOMALY, etc.
    severity: Literal["HIGH", "MEDIUM", "LOW"]

    # 证据
    patient_id: Optional[str] = None
    hospital_code: Optional[str] = None
    medfee_sumamt: Optional[float] = None
    frequency: Optional[int] = None

    # 数据溯源
    source_query_id: str = Field(..., description="来源查询 ID")
    evidence_hash: str = Field(..., description="证据数据哈希")

class AuditReport(BaseModel):
    """审计报告契约"""
    report_id: str
    report_hash: str

    # 报告内容
    findings: List[Finding] = Field(default_factory=list)
    evidence_chain: List[Dict] = Field(default_factory=list)

    # 完整性报告
    integrity_report: Dict = Field(default_factory=dict)
    data_loss_warnings: List[str] = Field(default_factory=list)

    # 统计摘要
    total_cases_scanned: int = 0
    high_risk_cases_found: int = 0
    p95_threshold: Optional[float] = None

    created_at: datetime = Field(default_factory=datetime.now)
```

#### 3.2.2 AST 级 SQL 引擎 (AST-Based SQL Engine)

**设计目标**：所有 SQL 操作（生成、安全校验、LIMIT 添加、方言转换）必须基于 AST，禁止字符串级操作。

```python
# engine/ast_sql_engine.py

import sqlglot
from sqlglot import exp
from sqlglot.optimizer import normalize, optimize
from typing import Optional, List
from contracts.query_contract import QueryResult, QueryType

class ASTSQLEngine:
    """AST 级 SQL 处理引擎"""

    def __init__(self, dialect: str = "clickhouse"):
        self.dialect = dialect

    # ========== SQL 生成 ==========

    def build_baseline_query(
        self,
        table: str,
        metric: str,
        quantile: float = 0.95,
        time_filter: Optional[exp.Expression] = None
    ) -> exp.Select:
        """构建 P95/P99 基线查询（AST 级）"""
        # 使用 sqlglot 构建 AST，而不是拼接字符串
        quantile_func = exp.Anonymous(
            this=f"quantile({quantile})",
            expressions=[exp.Column(this=metric)]
        )

        ast = exp.Select(
            expressions=[exp.Alias(this=quantile_func, alias="baseline")],
            from=exp.Table(this=table)
        )

        if time_filter:
            ast = ast.where(time_filter)

        # 标记查询类型
        ast.meta["query_type"] = QueryType.STATS

        return ast

    def build_core_query(
        self,
        table: str,
        columns: List[str],
        threshold: float,
        metric: str,
        time_filter: Optional[exp.Expression] = None,
        order_by: Optional[str] = None,
        limit: int = 100
    ) -> exp.Select:
        """构建核心业务查询（AST 级）"""
        col_exprs = [exp.Column(this=c) for c in columns]

        # WHERE 条件：metric > threshold
        threshold_filter = exp.GT(
            this=exp.Column(this=metric),
            expression=exp.Literal.number(threshold)
        )

        ast = exp.Select(
            expressions=col_exprs,
            from=exp.Table(this=table)
        )

        # 组合时间过滤 + 阈值过滤
        if time_filter:
            combined_filter = exp.And(this=time_filter, expression=threshold_filter)
            ast = ast.where(combined_filter)
        else:
            ast = ast.where(threshold_filter)

        # ORDER BY
        if order_by:
            ast = ast.order_by(exp.Order(
                this=exp.Column(this=order_by),
                desc=True
            ))

        # LIMIT（AST 级添加，不会误加到子查询）
        ast = ast.limit(exp.Limit(expression=exp.Literal.number(limit)))

        # 标记查询类型
        ast.meta["query_type"] = QueryType.CORE

        return ast

    def build_aggregate_query(
        self,
        base_query: exp.Select,
        group_by_cols: List[str],
        agg_func: str = "COUNT",
        agg_col: Optional[str] = None,
        order_desc: bool = True,
        limit: int = 100
    ) -> exp.Select:
        """构建聚合查询（基于已有查询）"""
        # GROUP BY 表达式
        group_exprs = [exp.Column(this=c) for c in group_by_cols]

        # 聚合函数
        if agg_func == "COUNT":
            agg_expr = exp.Count(this=exp.Column(this=agg_col) if agg_col else exp.Star())
        elif agg_func == "SUM":
            agg_expr = exp.Sum(this=exp.Column(this=agg_col))

        # 构建聚合 AST
        ast = base_query.copy()
        ast = ast.group_by(*group_exprs)
        ast = ast.order_by(exp.Order(this=agg_expr, desc=order_desc))
        ast = ast.limit(exp.Limit(expression=exp.Literal.number(limit)))

        ast.meta["query_type"] = QueryType.AGGREGATE

        return ast

    # ========== AST 级安全校验 ==========

    def validate_sql(self, ast: exp.Select) -> tuple[bool, List[str]]:
        """AST 安全校验"""
        errors = []

        # 1. 堆叠查询检测（AST 级）
        # sqlglot 解析时就已分离，无需字符串检测

        # 2. 禁用表检测（AST 级遍历）
        for table in ast.find_all(exp.Table):
            if not self._is_table_allowed(table.name):
                errors.append(f"表 {table.name} 不在白名单")

        # 3. 禁用函数检测
        for func in ast.find_all(exp.Anonymous):
            if func.name.upper() in self._disallowed_functions():
                errors.append(f"函数 {func.name} 被禁用")

        # 4. 子查询深度检测
        subquery_count = len(list(ast.find_all(exp.Subquery)))
        if subquery_count > 3:
            errors.append(f"子查询嵌套过深: {subquery_count} 层")

        return len(errors) == 0, errors

    # ========== AST 级 LIMIT 添加 ==========

    def ensure_limit(self, ast: exp.Select, default_limit: int = 100) -> exp.Select:
        """AST 级 LIMIT 添加（不会误加到子查询）"""
        # 检查外层是否已有 LIMIT
        if ast.limit is None:
            ast = ast.limit(exp.Limit(expression=exp.Literal.number(default_limit)))

        return ast

    # ========== 查询类型识别 ==========

    def classify_query(self, ast: exp.Select) -> QueryType:
        """AST 级查询类型识别（替代 ProbeGuard）"""
        # 1. 统计分析：包含 quantile/avg/sum/stddev 且无明细列
        if self._has_stats_func(ast) and not self._has_detail_columns(ast):
            return QueryType.STATS

        # 2. 探针查询：STARTS WITH SHOW/DESC/EXPLAIN
        if isinstance(ast, exp.Show) or isinstance(ast, exp.Describe):
            return QueryType.PROBE

        # 3. 简单计数：只有 COUNT(*) 且无 JOIN/GROUP BY
        if self._is_simple_count(ast):
            return QueryType.PROBE

        # 4. 核心业务：有 WHERE 条件 + ORDER BY + LIMIT
        if ast.where and ast.order_by and ast.limit:
            return QueryType.CORE

        # 5. 聚合查询：有 GROUP BY
        if ast.find(exp.Group):
            return QueryType.AGGREGATE

        # 默认：核心业务
        return QueryType.CORE

    def _has_stats_func(self, ast: exp.Select) -> bool:
        stats_funcs = ["quantile", "avg", "median", "stddev", "variance"]
        for func in ast.find_all(exp.Anonymous):
            if func.name.lower() in stats_funcs:
                return True
        return False

    def _has_detail_columns(self, ast: exp.Select) -> bool:
        # 检查是否有非聚合列
        for expr in ast.expressions:
            if isinstance(expr, exp.Column) and not isinstance(expr.parent, exp.Func):
                return True
        return False

    def _is_simple_count(self, ast: exp.Select) -> bool:
        # 只有 COUNT(*) 或 MIN/MAX(time) 且无其他业务逻辑
        has_join = ast.find(exp.Join) is not None
        has_groupby = ast.find(exp.Group) is not None

        if has_join or has_groupby:
            return False

        # 检查表达式
        for expr in ast.expressions:
            if isinstance(expr, exp.Count) or isinstance(expr, exp.Min) or isinstance(expr, exp.Max):
                continue
            if isinstance(expr, exp.Alias):
                if isinstance(expr.this, (exp.Count, exp.Min, exp.Max)):
                    continue
            return False

        return True

    # ========== 执行 ==========

    def execute(self, ast: exp.Select, executor) -> QueryResult:
        """执行 SQL 并返回契约对象"""
        # 转换为 ClickHouse 语法
        sql = ast.sql(dialect=self.dialect)

        # 计算 AST 哈希
        ast_hash = hashlib.sha256(ast.sql().encode()).hexdigest()[:16]

        # 执行
        result = executor.execute(sql)

        # 构建契约对象
        return QueryResult(
            query_id=f"qry_{ast_hash}",
            sql_ast_hash=ast_hash,
            query_type=ast.meta.get("query_type", QueryType.CORE),
            raw_records=result.data,
            affected_rows=len(result.data),
            columns=result.columns,
            execution_time_ms=result.execution_time,
            data_hash=""  # 由 validator 自动计算
        )
```

#### 3.2.3 数据完整性审计层 (Data Integrity Auditor)

**设计目标**：在 Reporter 之前，有一个专门节点校验数据完整性，确保从 CK 查出的数据没有被丢失。

```python
# auditor/data_integrity_auditor.py

from contracts.query_contract import QueryResult, AuditedData, QueryType
from typing import List, Dict
import logging

logger = logging.getLogger(__name__)

class DataIntegrityAuditor:
    """数据完整性审计器"""

    # 历史数据哈希（用于追踪）
    _data_trace_registry: Dict[str, List[str]] = {}

    def audit(self, query_result: QueryResult) -> AuditedData:
        """审计查询结果完整性"""
        warnings = []
        integrity_score = 1.0

        # 1. 空数据检测
        if query_result.is_empty():
            warnings.append(f"查询 {query_result.query_id} 返回空数据")
            integrity_score *= 0.5

        # 2. 行数突变检测（与历史对比）
        expected_rows = self._get_expected_rows(query_result.query_type)
        if query_result.affected_rows < expected_rows * 0.8:
            warnings.append(
                f"行数突变: 期望 {expected_rows}, 实际 {query_result.affected_rows}"
            )
            integrity_score *= 0.7

        # 3. 高体量数据警告
        if query_result.is_high_volume():
            warnings.append(
                f"高体量数据: {query_result.affected_rows} 行，可能需要分页"
            )

        # 4. 查询类型校验
        if query_result.query_type == QueryType.PROBE:
            if query_result.affected_rows > 1000:
                warnings.append(
                    f"探针查询返回过多数据: {query_result.affected_rows} 行"
                )

        # 5. 数据哈希追踪
        data_trace = self._record_data_trace(query_result)

        # 6. 核心查询完整性校验（重点）
        if query_result.query_type == QueryType.CORE:
            # 检查是否有高风险数据丢失
            if query_result.affected_rows < 10:
                warnings.append(
                    f"核心查询返回数据过少: {query_result.affected_rows} 行"
                )
                integrity_score *= 0.6

        # 记录审计日志
        self._log_audit(query_result, integrity_score, warnings)

        return AuditedData(
            query_result=query_result,
            integrity_score=integrity_score,
            data_trace=data_trace,
            warnings=warnings,
            is_probe=query_result.query_type == QueryType.PROBE,
            is_core=query_result.query_type == QueryType.CORE
        )

    def _get_expected_rows(self, query_type: QueryType) -> int:
        """根据查询类型获取期望行数"""
        if query_type == QueryType.STATS:
            return 1  # P95 基线只有 1 行
        elif query_type == QueryType.PROBE:
            return 10  # 探针查询期望少量行
        elif query_type == QueryType.CORE:
            return 100  # 核心业务查询期望 100 行
        elif query_type == QueryType.AGGREGATE:
            return 50  # 聚合查询期望 50 行
        return 100

    def _record_data_trace(self, query_result: QueryResult) -> List[str]:
        """记录数据血缘追踪"""
        trace_id = query_result.query_id
        self._data_trace_registry[trace_id] = [
            f"CK_Query:{query_result.query_id}",
            f"Rows:{query_result.affected_rows}",
            f"Hash:{query_result.data_hash}",
            f"Type:{query_result.query_type}"
        ]
        return self._data_trace_registry[trace_id]

    def _log_audit(self, query_result: QueryResult, score: float, warnings: List[str]):
        """记录审计日志"""
        if warnings:
            logger.warning(
                f"[DataIntegrity] 查询 {query_result.query_id} 完整性得分: {score:.2f}, "
                f"警告: {warnings}"
            )
        else:
            logger.info(
                f"[DataIntegrity] 查询 {query_result.query_id} 完整性得分: {score:.2f}, "
                f"数据完整，类型: {query_result.query_type}"
            )
```

#### 3.2.4 结构化报告渲染器 (Structured Report Renderer)

**设计目标**：基于强类型 AuditedData 生成报告，无需 regex/ast.literal_eval 解析。

```python
# rendering/structured_report_renderer.py

from contracts.query_contract import AuditedData, AuditReport, Finding, QueryType
from typing import List, Dict
import logging

logger = logging.getLogger(__name__)

class StructuredReportRenderer:
    """结构化报告渲染器（无需字符串解析）"""

    def render(self, audited_data: AuditedData, context: Dict) -> AuditReport:
        """基于强类型数据生成报告"""
        report_id = f"report_{audited_data.query_result.query_id}"

        findings = []
        evidence_chain = []

        # 1. 根据查询类型处理
        query_result = audited_data.query_result

        if query_result.query_type == QueryType.CORE:
            # 核心业务查询：生成高风险发现
            findings = self._extract_high_risk_findings(query_result)

        elif query_result.query_type == QueryType.AGGREGATE:
            # 聚合查询：生成频次发现
            findings = self._extract_frequency_findings(query_result)

        elif query_result.query_type == QueryType.STATS:
            # 统计查询：记录基线证据
            evidence_chain = self._extract_baseline_evidence(query_result)

        # 2. 处理数据完整性警告
        data_loss_warnings = []
        if audited_data.integrity_score < 0.8:
            data_loss_warnings = audited_data.warnings
            logger.warning(
                f"[ReportRenderer] 数据完整性得分 {audited_data.integrity_score:.2f}, "
                f"生成部分报告并附带警告"
            )

        # 3. 构建完整性报告
        integrity_report = {
            "integrity_score": audited_data.integrity_score,
            "data_trace": audited_data.data_trace,
            "warnings": audited_data.warnings,
            "is_complete": audited_data.integrity_score >= 0.8
        }

        # 4. 统计摘要
        total_scanned = context.get("total_scanned", 0)
        p95_threshold = context.get("p95_threshold")

        return AuditReport(
            report_id=report_id,
            report_hash=self._compute_report_hash(findings),
            findings=findings,
            evidence_chain=evidence_chain,
            integrity_report=integrity_report,
            data_loss_warnings=data_loss_warnings,
            total_cases_scanned=total_scanned,
            high_risk_cases_found=len(findings),
            p95_threshold=p95_threshold
        )

    def _extract_high_risk_findings(self, query_result: QueryResult) -> List[Finding]:
        """从核心查询提取高风险发现"""
        findings = []

        for i, record in enumerate(query_result.raw_records):
            finding = Finding(
                finding_id=f"{query_result.query_id}_finding_{i}",
                finding_type="HIGH_VALUE",
                severity="HIGH" if record.get("medfee_sumamt", 0) > 300 else "MEDIUM",
                patient_id=record.get("psn_no"),
                hospital_code=record.get("fixmedins_code"),
                medfee_sumamt=record.get("medfee_sumamt"),
                source_query_id=query_result.query_id,
                evidence_hash=query_result.data_hash
            )
            findings.append(finding)

        return findings

    def _extract_frequency_findings(self, query_result: QueryResult) -> List[Finding]:
        """从聚合查询提取频次发现"""
        findings = []

        for i, record in enumerate(query_result.raw_records):
            freq = record.get("COUNT(setl_id)", record.get("count(*)", 0))
            finding = Finding(
                finding_id=f"{query_result.query_id}_freq_{i}",
                finding_type="HIGH_FREQ",
                severity="HIGH" if freq > 1000 else "MEDIUM",
                patient_id=record.get("psn_no"),
                hospital_code=record.get("fixmedins_code"),
                frequency=freq,
                source_query_id=query_result.query_id,
                evidence_hash=query_result.data_hash
            )
            findings.append(finding)

        return findings

    def _extract_baseline_evidence(self, query_result: QueryResult) -> List[Dict]:
        """从统计查询提取基线证据"""
        return [
            {
                "type": "P95_THRESHOLD",
                "value": record.get("baseline", record.get("quantile(0.95)(medfee_sumamt)")),
                "query_id": query_result.query_id,
                "data_hash": query_result.data_hash
            }
            for record in query_result.raw_records
        ]

    def _compute_report_hash(self, findings: List[Finding]) -> str:
        """计算报告哈希"""
        import hashlib
        import json
        content = json.dumps([f.dict() for f in findings], sort_keys=True, default=str)
        return hashlib.sha256(content.encode()).hexdigest()[:16]
```

---

## 四、实施路线图

### 4.1 分阶段实施

| 阶段 | 目标 | 周期 | 关键交付物 |
|------|------|------|------------|
| **Phase 1: 契约层** | 建立强类型数据契约 | 2 周 | contracts/*.py, QueryResult/AuditedData/AuditReport |
| **Phase 2: AST 引擎** | 替换字符串级 SQL 操作 | 3 周 | ASTSQLEngine, AST 级 ProbeGuard, AST 级 LIMIT |
| **Phase 3: 完整性审计** | 数据完整性校验节点 | 1 周 | DataIntegrityAuditor, 数据血缘追踪 |
| **Phase 4: 报告重构** | 结构化报告渲染器 | 2 周 | StructuredReportRenderer, 移除 regex 解析 |
| **Phase 5: 流水线整合** | 统一数据管道 | 1 周 | PipelineOrchestrator, 端到端测试 |

### 4.2 Phase 1 详细任务

```
Week 1:
├── Day 1-2: 设计 contracts/query_contract.py
│   ├── QueryResult 模型
│   ├── AuditedData 模型
│   ├── AuditReport 模型
│   └── Finding 模型
│
├── Day 3-4: 改造 coder_agent.py
│   ├── execute_audit_sql 返回 QueryResult
│   ├── 移除 raw_data 字符串传递
│   └── 添加 query_type 标记
│
└── Day 5: 单测
│   ├── test_query_contract.py
│   └── test_coder_agent_contract.py

Week 2:
├── Day 1-3: 改造 agent_graph.py
│   ├── State.sql_query → State.query_result (QueryResult)
│   ├── 节点间传递 AuditedData
│   └── 添加 integrity_score 字段
│
├── Day 4-5: 改造 sql_tools.py
│   ├── _sanitize_results 返回 QueryResult
│   ├── 移除字符串返回
│   └── 添加 data_hash 计算
```

### 4.3 Phase 2 详细任务

```
Week 1:
├── Day 1-2: 实现 ASTSQLEngine
│   ├── sqlglot 集成
│   ├── build_baseline_query
│   ├── build_core_query
│   ├── build_aggregate_query
│   └── ensure_limit (AST 级)
│
├── Day 3-4: AST 级 ProbeGuard
│   ├── classify_query (AST 级)
│   ├── 移除关键词判断
│   ├── 替换 probe_guard.py
│   └── 单测 test_ast_probe_guard.py
│
├── Day 5: AST 级安全校验
│   ├── validate_sql (AST 级)
│   ├── 移除字符串堆叠检测
│   └── 单测 test_ast_validation.py

Week 2:
├── Day 1-2: 改造 funnel.py
│   ├── build_statistical_baseline 使用 ASTSQLEngine
│   ├── 移除字符串拼接
│   ├── 一体化执行基线 + 业务查询
│
├── Day 3-4: 改造 security.py
│   ├── ensure_limit 使用 AST 级
│   ├── 移除字符串级 LIMIT 添加
│   └── 单测 test_ast_limit.py
│
├── Day 5: 集成测试
│   ├── test_ast_engine_integration.py
│   └── 回归测试现有场景
```

### 4.4 关键文件改造清单

| 原文件 | 改造动作 | 新文件/模块 |
|--------|----------|-------------|
| `app/core/state.py` | State.sql_query → State.query_result | `contracts/state_contract.py` |
| `app/agents/coder_agent.py` | 返回 QueryResult | `agents/coder_agent_v2.py` |
| `app/skills/probe_guard.py` | AST 级判断 | `engine/ast_probe_guard.py` |
| `app/skills/security.py` | AST 级 LIMIT | `engine/ast_security.py` |
| `app/reporting/report_renderer.py` | 基于 AuditedData | `rendering/structured_renderer.py` |
| `app/core/funnel.py` | AST 级 SQL 构建 | `engine/funnel_ast.py` |
| `app/core/agent_graph.py` | 数据管道重构 | `core/pipeline_orchestrator.py` |
| `app/skills/sql_tools.py` | 返回 QueryResult | `tools/sql_tools_v2.py` |

---

## 五、风险与缓解

### 5.1 技术风险

| 风险 | 影响 | 缓解措施 |
|------|------|----------|
| sqlglot 对 ClickHouse 方言支持不全 | AST 转换可能失败 | 增加 ClickHouse 方言扩展，Fallback 到字符串 |
| 现有测试覆盖不足 | 回归风险 | Phase 0 先补充测试，每个 Phase 都有单测 |
| Pydantic 序列化性能 | 大数据量时性能下降 | 分页处理，只校验哈希不校验全量 |

### 5.2 业务风险

| 风险 | 影响 | 缓解措施 |
|------|------|----------|
| 重构期间服务中断 | 用户无法使用 | 分阶段上线，旧系统并行运行 |
| 报告格式变化 | 用户习惯改变 | 保持对外接口不变，只改内部实现 |

---

## 六、验收标准

### 6.1 功能验收

| 标准 | 验证方法 |
|------|----------|
| 从 CK 查出的 100 条高风险 case，100% 到达用户 | 端到端测试，对比 QueryResult.affected_rows 与 AuditReport.high_risk_cases_found |
| ProbeGuard 不再误判核心查询 | 单测：核心业务 SQL（有 WHERE + ORDER BY + LIMIT）始终标记为 CORE |
| report_renderer 不再崩溃 | 单测：AuditedData 解析成功率 100% |
| P95 阈值准确 | 单测：build_baseline_query 不添加 LIMIT，直接在全集上计算 |

### 6.2 性能验收

| 标准 | 目标值 |
|------|--------|
| 数据契约序列化开销 | < 5ms（1000 行数据） |
| AST 构建开销 | < 10ms（复杂 SQL） |
| 完整性审计开销 | < 5ms |

---

## 七、附录

### A. sqlglot AST 示例

```python
import sqlglot

# 解析 SQL
ast = sqlglot.parse_one(
    "SELECT psn_no, medfee_sumamt FROM fqz_gz_jzsj_all_ql WHERE medfee_sumamt > 213.6 LIMIT 100",
    dialect="clickhouse"
)

# 遍历 AST
for table in ast.find_all(exp.Table):
    print(table.name)  # fqz_gz_jzsj_all_ql

for condition in ast.find_all(exp.Where):
    print(condition.sql())  # medfee_sumamt > 213.6

# AST 级修改
ast = ast.limit(exp.Limit(expression=exp.Literal.number(200)))

# 转换为 SQL
sql = ast.sql(dialect="clickhouse")
```

### B. 数据契约流转示例

```python
# CK 执行
query_result = QueryResult(
    query_id="qry_abc123",
    sql_ast_hash="a1b2c3d4",
    query_type=QueryType.CORE,
    raw_records=[{"psn_no": "xxx", "medfee_sumamt": 414.0}],
    affected_rows=100,
    ...
)

# 完整性审计
audited_data = DataIntegrityAuditor().audit(query_result)
# audited_data.integrity_score = 0.95
# audited_data.warnings = []

# 报告渲染
report = StructuredReportRenderer().render(audited_data, {"p95_threshold": 213.6})
# report.high_risk_cases_found = 100
# report.findings = [...]
```

---

**架构师签名**: Claude
**审核状态**: 待评审