> 源码精读沿用旧编号。返回新主线 [第 7 章](../course/07.md)。示例使用合成数据，仅演示待核查线索。

# 第 5 章 物理 Schema 注入与 Text-to-SQL 引擎（SQLEXEC）

> **本章学习目标**
> 1. 理解为什么传统 RAG 式的「按 top-k 召回字段片段」在企业 Text-to-SQL 中可能漏掉相关字段，让模型猜测字段名。
> 2. 读懂 `schema_registry.yaml` 的内容：场景选表映射、表间关联配置、合法表前缀白名单与常见虚构表名拒绝列表。
> 3. 掌握 `SchemaInjector` 怎样先定位目标表，再注入该表的完整字段 DDL。
> 4. 阅读 `AuditCoderAgent`（`coder_agent.py`），理解工具权限裁剪、快路直通与**已取得查询结果的保留机制**。

---

## 5.1 业务表字段多时，为什么只取最匹配的字段可能漏信息？

当数据库只有 2 张表、每张表 5 个字段时，把全部 DDL 贴进 System Prompt 就能解决大部分问题。但生产库里有多张业务宽表（`domains/hsa/configs/schema_registry.yaml` 中登记了 8 张表的完整字段定义，并维护了 27 个表别名），全塞进去会占用大量上下文，也容易干扰模型注意力。

早期一些 Text-to-SQL 方案尝试过“把所有表的字段拆成碎片做向量检索，每次取 top-10 字段拼进 Prompt”。这样做会遇到问题：

- 检索召回了 `hilist_name`（项目名称）和 `det_item_fee_sumamt`（金额），却漏掉了同一张表里的 `gend`（性别）或 `city_name`（地市）；
- 大模型看到缺字段，就会顺手编造一个 `gender` 或 `city`——**生成的字段可能实际不存在**。

Argus-Agent 的做法是：**先按问题分类确定目标表，再对该表注入全量物理字段 DDL**。

---

## 5.2 唯一事实源：`schema_registry.yaml`

在 `domains/hsa/configs/schema_registry.yaml` 文件顶部写着一条约定：

> 所有模块（`security`、`prompts`、`audit_rules`、`tools`、`agent_graph`）都必须从此处读取表名与字段信息，严禁硬编码。

这份 YAML 配置文件承担四项职责。

### 1. 场景到物理表的映射（`scene_table_mapping`）

文件里登记了 6 条场景映射，下面是其中两条：

```yaml
# 源码位置：domains/hsa/configs/schema_registry.yaml（节选）
scene_table_mapping:
  - scenes: ["门诊明细", "分解收费", "药品", "妇科", "耗材", "冲正", "退费", "离群"]
    table: "fqz_fymx_test"
    reason: "门诊与费用明细表，包含真实中文机构名、药品名(hilist_name)、项目金额(det_item_fee_sumamt)及性别(gend)。注意若用户未明确限定年份，切勿擅自追加2024过滤。"

  - scenes: ["住院", "药店购药", "分解住院", "重叠住院", "统筹基金", "纯自费"]
    table: "fqz_gz_jzsj_all_ql"
    reason: "结算主记录表，包含住院/药店汇总数据。fixmedins_name 是加密字段。"
```

这里的 `reason` 不仅给人看，也会作为提示信息注入给模型——例如提醒模型 `fqz_gz_jzsj_all_ql` 里的 `fixmedins_name` 是加密字段，而 `fqz_fymx_test` 里才是真实中文机构名，避免模型选错表查出空结果。

### 2. 表间关联配置（`table_relation_graph`）

当主表被选中、且用户问题包含跨表关联词（如“跨市”“行政区划”“医院级别”）时，系统按配置自动拉入字典辅表（`auto_pull`）：

```yaml
# 源码位置：domains/hsa/configs/schema_registry.yaml（节选）
table_relation_graph:
  fqz_fymx_test:
    auto_pull:
      - table: "fqz_hilist_dict"
        pull_keywords: ["药品", "耗材", "诊疗项目", "hilist", "目录"]
        hint: "药品/诊疗项目目录字典"
```

### 3. 合法表前缀白名单与常见虚构表名拒绝列表

```yaml
# 源码位置：domains/hsa/configs/schema_registry.yaml（节选）
valid_table_prefixes:
  - "fqz_"

forbidden_table_names:
  - patient_info
  - medical_fees
  - users
  - orders
  - settlements
  # 文件中还列出了 disease_policy、patient_records
```

大模型在英文语料里见多了 `users`、`orders`、`patient_info`，容易把这些假表名写进 SQL。把白名单前缀 `fqz_` 和常见的虚构表名统一收口到配置里，下游的 `SQLGuardian`（第 6 章详解）直接照单拦截。

---

## 5.3 `SchemaInjector`：先选表，再注入完整字段 DDL

打开 `domains/hsa/skills/schema/schema_injector.py`，`SchemaInjector.inject()` 的执行流程如下：

1. **识别数据域**：调用 `self.semantic_classify(user_question)`（底层整合 BM25 + 跨域概念本体 + Embedding 混合召回，见 `schema_domain_router.py`），确定本次提问涉及的数据域与目标物理表列表 `target_tables`。
2. **装配全量字段**：从 `schema_manager` 读取目标表的**全部物理字段、类型、中文语义说明**，并附带该表的真实时间边界（`get_table_time_bounds`，防止模型猜测 `WHERE date >= '2025-01-01'` 查出空集）。
3. **声明约束**：在注入文本顶部写明边界——“你只能使用以下完整物理字段清单，严禁编造任何不在此列表中的字段名”。

这样，模型不需要背诵库表结构，每次写 SQL 前都能看到目标表的完整物理字段。

---

## 5.4 源码精读：`AuditCoderAgent`（`SQLEXEC` 节点）

有了方法论和物理 Schema，控制权就交给了 `domains/hsa/agents/coder_agent.py` 中的 `AuditCoderAgent`。它的执行链路可以画成一张 6 步流程图：

```mermaid
flowchart TD
    IN["PLANNER 方法论 + AuditState"] --> RBAC["1. 工具权限裁剪\n_resolve_coder_tools（角色过滤 + 白名单）"]
    RBAC --> FAST{"2. 是否命中 fast_route_id？"}
    FAST -->|是| BYPASS["execute_fast_route_bypass\n跳过 LLM 直接调用规则/算法算子"]
    FAST -->|否| INFER["3. 注入全量 DDL + 调 LLM 生成工具调用\ncoordinate_coder_inference"]
    INFER --> G2{"4. Gate 2 预检\ncheck_pre_execution_gate (sqlglot AST)"}
    G2 -->|拦截| SAFE1["若已有有效查询结果则保留交付\n否则写 error_log 交 CRITIC"]
    G2 -->|放行| EXEC["5. 并行执行工具查 ClickHouse\n_invoke_tools_parallel"]
    EXEC --> G3["6. Gate 3 语义/数值门控\ncheck_post_execution_gate"]
    BYPASS --> G3
```

`coder_agent.py` 中有三个值得重点看的设计。

### 1. 工具白名单 + 按角色的权限过滤

Coder 节点不会把整个仓库的工具都绑给大模型，而是先用 `_CORE_CODER_TOOLS` 白名单收口（只允许 `execute_audit_sql`、`calculator`、`get_table_schema`、`audit_medical_rule`、`query_law_database`、`query_knowledge_base` 这 6 个工具），再按当前请求者的 `user_id` 经 `permission_manager.filter_skills` 做 RBAC（基于角色的权限控制）过滤：

```python
# 源码位置：domains/hsa/agents/coder_agent.py
def _resolve_coder_tools(self, state: Dict[str, Any]) -> List[Any]:
    user_id = (state.get("metadata") or {}).get("user_id", "default_admin")
    all_tools = skill_registry.get_all_skills()
    filtered_tools = permission_manager.filter_skills(user_id, all_tools)
    return [t for t in filtered_tools if getattr(t, "name", "") in _CORE_CODER_TOOLS]
```

### 2. 已取得查询结果的保留机制

假设第 1 步 Coder 已经跑完核心审计 SQL、通过了校验并拿到真实 `raw_data`，结果第 2 步模型想再补查一句辅助 SQL，却触发了重试上限或 Gate 2 拦截。

如果直接返回 `error_log`，前面已经拿到的合法查询结果就浪费了。`_handle_max_retries` 和 `_build_pre_check_failure_patch` 的处理方式是：

```python
# 源码位置：domains/hsa/agents/coder_agent.py
preserved_raw_data = state.get("raw_data", "")
has_valid_execution = state.get("sql_validated", False) and bool(preserved_raw_data)
if has_valid_execution:
    return {
        "error_log": None,
        "sql_validated": True,
        "sql_query": core_sql,
        "sql_history": history_sql,
        "raw_data": preserved_raw_data,
        "retry_count": retry,
        "execution_trace": tracer.to_legacy_list(),
    }
```

只要前面已经拿到通过校验的有效结果，就保留结果、清空报错，交给下游渲染报告，提高复杂查询的端到端成功率。

### 3. 探库 SQL 识别与重复 SQL 检测

模型在写主审计 SQL 之前，有时会先发一句 `SELECT * FROM fqz_fymx_test LIMIT 5` 看看数据样子。`is_probe_query`（`app/skills/security/probe_guard.py`）会把这类探库语句与真正的核心审计 SQL 区分开（`resolve_core_audit_sql`），确保最终写入报告和经验库的是核心业务 SQL 而不是预览 SQL；同时 `_has_duplicate_sql` 检测模型是否连续两次发出完全一样的 SQL，及时退出重复循环。

---

## 5.5 动手实验：离线测试 Schema 注入与 Coder 门控

运行以下命令（不消耗 LLM），验证 Schema 路由注入与 Coder 节点的离线单元测试：

```powershell
pytest tests/unit -k "schema_injector or coder" -o "addopts="
```

也可以用一行命令查看 `SchemaInjector` 对“益母草颗粒”问题注入了哪些表：

```powershell
python -c "from domains.hsa.skills.schema.schema_injector import schema_injector; print(schema_injector.get_target_tables('查一下六盘水市男性患者开具益母草颗粒的违规明细'))"
```

---

## 5.6 本章小结与思考题

到这里，核心执行主干 `ALIGNER -> PLANNER -> SQLEXEC` 已经串起来了：

- `ALIGNER` 把模糊输入变成清楚的命题；
- `PLANNER` 用三步规划流程产出精简方法论；
- `SQLEXEC` 用唯一事实源注入全量 DDL、按权限裁剪工具，并保留已取得的查询结果。

### 课后思考

1. 对比“把所有表字段拆碎做向量 top-k 召回”与“先按问题路由到目标表，再注入该表全量字段 DDL”两种方案：在什么情况下后者也会遇到瓶颈（例如单张宽表有 300 个字段）？此时应该如何配合 `SchemaFieldPruner`（`schema_field_pruner.py`）做字段裁剪？
2. 为什么在 `schema_registry.yaml` 中要把“合法表前缀 `fqz_`”和“常见虚构表名拒绝列表”都配置出来？只保留白名单够不够？

---

下一章用 `sqlglot` 解析候选 SQL，检查语句结构、危险操作和已知的逻辑矛盾。

---

[返回学习路线](../README.md) · [经典场景与自测问题清单](../extra/classic-scenarios-and-questions.md)
