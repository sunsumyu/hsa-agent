> 源码精读沿用旧编号。返回新主线 [第 8 章](../course/08.md)。示例使用合成数据，仅演示待核查线索。

# 第 6 章 用 sqlglot 检查 SQL 的安全性与逻辑

> **本章学习目标**
> 1. 理解为什么企业 Text-to-SQL 的安全与业务正确性不能只靠 Prompt 约束或简单正则匹配。
> 2. 识别四类常见 SQL 逻辑问题：越权写操作、不存在的表或字段、恒假互斥谓词、主客体颠倒与单行伪排除。
> 3. 阅读 `app/skills/security/security.py` 中的 `SQLGuardian.validate_sql()`，了解 11 步 SQL 检查与修正流程。
> 4. 理解怎样把“拦截报错”与“按规则修正（表名对齐、方言修复、租户隔离注入）”结合起来。

---

## 6.1 为什么正则拦不住大模型写的 SQL？

很多项目做 SQL 安全防护，第一反应是写几条正则：`if "DROP" in sql.upper(): raise Error`。这在生产环境不够用，原因有两个：

1. **正则分不清上下文**：查询里出现 `"UPDATE"` 字样的药品说明或注释，正则容易误杀；而面对注释绕过、子查询嵌套或方言变形，正则又容易漏防。
2. **比删库更常见、更隐蔽的是“语法完全合法但业务逻辑错误”的 SQL**：
   - **恒假互斥谓词**：在同一行数据上写 `WHERE hilist_name = 'A项目' AND hilist_name = 'B项目'`，数据库不报错，直接返回 0 行；
   - **单行伪排除**：排查“伴随依赖缺失”（做了 A 没做 B）时写 `WHERE hilist_name != 'B'`，把同一张单据里其他正常项目全当违规查了出来；
   - **主客体颠倒**：把筛查“目标人群（审计主体）”的条件与筛查“违规行为（违规客体）”的条件混写，导致漏查或错杀；
   - **漏写租户条件**：少写行政区划/统筹区隔离条件（`aaa027`），把其他地市的敏感数据查了出来。

Argus-Agent 用 `sqlglot` 把 SQL 解析成抽象语法树（AST）。程序按语句类型、表名和条件表达式检查规则，并修正已知的方言问题。

---

## 6.2 `SQLGuardian` 的 11 步 SQL 检查流程

打开 `app/skills/security/security.py`，核心入口 `SQLGuardian.validate_sql()` 会把大模型生成的每条候选 SQL（无论是准备执行还是准备写入经验库）送入按顺序执行的检查与修正流程：

```mermaid
flowchart TD
    SQL["大模型生成的原始 SQL"] --> S1["1. 防注入预检\nclean_and_check_injection（拦截堆叠分号与 NoSQL）"]
    S1 --> S2["2-3. 表名对齐与字段纠错\nSchemaGrounder 表名对齐 + FieldKG 字段图谱纠错"]
    S2 --> S4["4. sqlglot AST 解析与恒假矛盾拦截\nparse_ast + audit_contradiction"]
    S4 --> S5["5-6. 白名单与只读门禁\n表前缀白名单(fqz_) / 场景表校验 / 拦截 DDL 和 DML"]
    S5 --> S7["7. 修正已知的 ClickHouse 方言问题\nClickHouseDialectHealer (_refine_sql_traps)"]
    S7 --> S8["8-9. 字段存在性与查询复杂度检查\n字段/函数物理存在性校验 + 复杂度审计"]
    S8 --> S10["10-11. 大小写对齐与租户隔离注入\n表名大小写对齐 + 自动注入统筹区过滤(aaa027)"]
    S10 --> OUT["输出可执行的 ClickHouse SQL"]
```

`app/skills/security/security.py` 中的真实代码如下：

```python
# 源码位置：app/skills/security/security.py
class SQLGuardian:
    """生产 SQL 安全检查入口：按规则在语句结构和条件表达式层面拦截。"""

    FORBIDDEN_KEYWORDS = [
        "DROP", "TRUNCATE", "DELETE", "UPDATE", "ALTER",
        "GRANT", "REVOKE", "REPLACE", "INSERT", "CREATE",
        "RENAME", "SYSTEM", "KILL"
    ]

    @classmethod
    def validate_sql(
        cls,
        sql: str,
        tenant_id: Optional[str] = None,
        expected_table: Optional[str] = None,
    ) -> str:
        # 1. 语法预检、字面量规整与防注入校验 (NoSQL & 堆叠分号拦截)
        clean_sql = gateway.clean_and_check_injection(sql)

        # 2. 表名对齐 (SchemaGrounder)
        clean_sql, _, _ = SchemaGrounder.ground_sql(clean_sql)

        # 3. 字段知识图谱纠错 (FieldKG)
        if field_kg is not None:
            clean_sql, kg_warnings = field_kg.sanitize_sql(clean_sql)

        # 4. AST 语法树解析与恒假语义拦截
        expression = gateway.parse_ast(clean_sql)
        gateway.audit_contradiction(clean_sql)

        # 5. 表名白名单与场景表映射校验
        gateway.audit_table_whitelist(expression)
        gateway.audit_expected_table(expression, expected_table=expected_table)

        # 6. 非法操作指令与深层 DDL/DML 节点拦截
        gateway.audit_disallowed_nodes(expression)

        # 7. 方言物理陷阱自动修复 (ClickHouseDialectHealer)
        expression = cls._refine_sql_traps(expression)

        # 8. 严格字段与函数物理存在性校验
        cls._validate_column_existence(expression)

        # 9. 复杂度审计
        cls._audit_expression_complexity(expression)

        # 10. ClickHouse 物理表名大小写自动对齐
        gateway.align_table_case(expression)

        # 11. 行政区划统筹区逻辑隔离注入
        expression = gateway.inject_tenant_isolation(expression, tenant_id=tenant_id)

        return expression.sql(dialect="clickhouse")
```

（说明：`gateway` 在方法内通过 `resolve_typed_service("sql_security_gateway", ...)` 取得，上面的代码省略了这一行导入式解析。）

---

## 6.3 这条流程里最值得借鉴的 4 个设计

### 1. 能按规则修正的错误无需再次调用模型

注意第 2、3、7、10 步：

- 大模型经常把 ClickHouse 大小写敏感的表名写错，或者把 MySQL 风格的日期函数直接搬进 ClickHouse；
- 如果每遇到这种小毛病就抛出异常让 `CRITIC` 重新诊断，一次往返会多花 3~5 秒和上千 Token；
- `SQLGuardian` 的做法是：**能用 `SchemaGrounder`、`FieldKG`、`ClickHouseDialectHealer` 和 `align_table_case` 确定性修好的，在 AST 阶段直接修复；真正涉及逻辑矛盾、越权或查询复杂度过高的，才抛出 `SecurityViolationError` / `SQLComplexityError` 拦截**。

### 2. 多租户隔离不靠大模型自己记得写 `WHERE`

第 11 步 `inject_tenant_isolation(expression, tenant_id=tenant_id)` 直接通过 `sqlglot` AST 在外层查询的 `WHERE` 子句中注入 `aaa027 = '<tenant_id>'`。程序在该步骤为查询加入当前租户的过滤条件，不依赖模型是否记得写。

### 3. 复杂度审计防止慢查询拖垮数据库

大模型写 `CROSS JOIN`、无 `LIMIT` 的全表明细扫描、或者多层嵌套子查询时，语法完全合法，但运行起来可能消耗大量内存。第 9 步 `_audit_expression_complexity` 在执行前就拦下复杂度高的查询，保护生产库稳定性。

### 4. 同一个入口，两处强制执行

根据 `AGENTS.md` 约束第 1 条，`SQLGuardian` 不只在 `SQLEXEC` 执行前检查（Gate 2），在 `CONSOLIDATOR` 把历史案例写入长期记忆库之前也会再次检查——确保**错误 SQL 既进不了数据库，也进不了记忆库**。

---

## 6.4 动手实验：离线验证 `SQLGuardian` 拦截规则

无需启动 ClickHouse，直接运行以下不调用模型的单元测试，观察 `SQLGuardian` 如何拦截注入、恒假矛盾、虚构表和 DDL 写操作：

```powershell
pytest tests/unit -k "sql_guardian or security or ast" -o "addopts="
```

同时推荐对照阅读：

- `app/skills/security/security.py`（206 行）
- `docs/guardrails_and_antipatterns.md`（收录了 SQL 校验、主客体约束与出口门禁等常见问题）

---

## 6.5 本章小结与思考题

AST 检查可以按规则修正已知的方言和大小写问题，也可以阻止已登记的危险操作、越权查询和逻辑矛盾。校验通过表示查询符合这些规则，业务口径仍需用测试数据核对。

### 课后思考

1. 为什么 `SQLGuardian.validate_sql()` 最终返回的是 `expression.sql(dialect="clickhouse")`（由 AST 重新生成的 SQL），而不是原样返回输入字符串？这样做有什么安全优势？
2. 如果一个查询里包含 `UNION ALL` 或 CTE（`WITH ... AS (...)`），第 11 步注入租户隔离条件时如果只插在最外层 `WHERE`，会有什么隐患？

---

下一章讲 SQL 被拒绝或执行异常时如何诊断、限制重试，以及哪些情况需要人工审批。

---

[返回学习路线](../README.md) · [经典场景与自测问题清单](../extra/classic-scenarios-and-questions.md)
