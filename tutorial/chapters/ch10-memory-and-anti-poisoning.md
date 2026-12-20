> 源码精读沿用旧编号。返回新主线 [第 12 章](../course/12.md)。示例使用合成数据，仅演示待核查线索。

# 第 10 章 记忆管理与经验写入校验（CONSOLIDATOR）

> **本章学习目标**
> 1. 理解为什么“让 Agent 自动记住历史成功案例”在生产环境中容易把错误查询当作经验反复复用。
> 2. 阅读 `domains/hsa/agents/consolidator_agent.py`，掌握保存前判断是否成功、AST 写入校验、`schema_hash` 指纹绑定与多 SQL 任务跳过单条缓存的做法。
> 3. 阅读 `app/core/memory/manager.py`，掌握四层记忆结构（语义 / 情景 / 感知 / 工作记忆）与“3 倍粗排 + 租户/用户隔离 + 混合精排”的两阶段检索。
> 4. 理解本地开发模式（SQLite/FAISS）与企业集群模式（Postgres/Milvus）的切换，以及后台定期清理。

---

## 10.1 错误查询如何被保存并反复使用？

长期记忆（Long-Term Memory）是很多 Agent 系统的核心能力：把过去跑通的 `(问题, SQL)` 存进向量库，下次遇到类似提问时直接拿来做示例或动作缓存命中，既快又准。

只要跑上几百次真实请求，缺少写入校验的记忆库就可能在保存错误查询：

- **错误样本写入**：某次 SQL 语法没错但逻辑写反了（或漏了过滤条件），系统误以为“没报错就是成功”并写进经验库；下次同类问题照抄这条错误 SQL，形成**反复放大的错误**。
- **表结构变更导致缓存过期**：ClickHouse 物理表新增或改名了字段，缓存里存的还是上个月的旧 SQL，一命中就报错。
- **多子任务局部覆盖全局**：复杂多专家（`L2_MULTI_AGENT`）任务跑了 4 条 SQL 拼出最终结果，如果把最后一条局部 SQL 当成整个问题的答案塞进单条动作缓存，下次命中就只查出 1/4 的数据。

Argus-Agent 用 **`AuditConsolidatorAgent`（经验写入入口）** 和 **`MemoryHub`（四层记忆管理）** 处理这三个问题。

---

## 10.2 源码精读：`CONSOLIDATOR` 保存经验前的四项检查

打开 `domains/hsa/agents/consolidator_agent.py`，所有写入操作前都会先经过纯函数 `extract_consolidation_payload(state)` 抽取出不可变强类型切片 `ConsolidationPayload`，再按以下顺序判断：

```mermaid
flowchart TD
    ST["上游 AuditState"] --> F1{"检查 1：是否成功完成\n有 tasks 且 SQL / 无 error_log / 有非失败 raw_data / sql_validated 不为 False"}
    F1 -->|不满足| SKIP1["跳过保存可复用的经验"]
    F1 -->|满足| F2{"检查 2：L2 多专家或多 SQL 检测\nexecution_tier == L2_MULTI_AGENT 或 len(sql_history) > 1？"}
    F2 -->|是| EP["跳过单条 ActionCache\n（防局部 SQL 覆盖整体语义）→ 仅写 Episodic"]
    F2 -->|否| F3{"检查 3：AST 写入校验\nvalidate_sql_for_consolidation(payload.sql)"}
    F3 -->|不通过| SKIP2["记录告警，拒绝写入经验库与动作缓存"]
    F3 -->|通过| F4["检查 4：带指纹双写\nexperience_manager + action_cache_manager\n（绑定 prompt_version + schema_hash）"]
    F4 --> EP["写入 memory_hub.episodic 情景记忆层"]
```

其中检查 3 和检查 4 的代码如下：

```python
# 源码位置：domains/hsa/agents/consolidator_agent.py
is_multi_sql_l2 = payload.execution_tier == "L2_MULTI_AGENT" or len(payload.sql_history) > 1
if not is_multi_sql_l2:
    sql_ok, guard_reason = validate_sql_for_consolidation(payload.sql)
    if not sql_ok:
        logger.warning(f"🚨 [Consolidator] SQL 未通过固化复用门禁 ({guard_reason})，跳过经验库与动作缓存")
    else:
        experience_manager.save_audit_experience(payload.tasks, payload.sql)
        if payload.user_input:
            current_fingerprint = {
                "prompt_version": "2.0",
                "schema_hash": schema_registry.get_schema_hash(),
            }
            action_cache_manager.save(
                payload.user_input,
                payload.sql,
                tasks=payload.tasks,
                methodology=payload.methodology,
                fingerprint=current_fingerprint,
            )
```

这里的 **`schema_hash` + `prompt_version` 双指纹**很实用：只要 `schema_registry.yaml` 里的物理表结构发生任何变动，`schema_hash` 就会变化，历史动作缓存自动失效，不用担心“改了表结构忘了清缓存”。另外，`validate_sql_for_consolidation`（`app/core/memory/consolidation_guard.py`）除了检查语法与危险操作，还会拒绝临时表 `fqz_temp_*` 和存在恒假矛盾的 SQL。

---

## 10.3 源码精读：`MemoryHub` 四层记忆与两阶段检索

打开 `app/core/memory/manager.py`，`MemoryHub` 是系统的记忆管理入口，支持按 `settings.memory_mode` 切换两种存储架构：

- **`LOCAL`（本地开发）**：`SQLite`（关系/情景） + `FAISS`（向量/语义与感知）；
- **`ENTERPRISE`（企业集群）**：`Postgres` 分布式连接池 + `Milvus` 分布式向量集群。

在逻辑层，它把记忆分为四类：

1. **工作记忆（`WorkingMemory`）**：内存 L0 + Redis L1，保存当前会话高频上下文；
2. **语义记忆（`SemanticMemory`）**：向量存储，沉淀通用业务规则与范例；
3. **情景记忆（`EpisodicMemory`）**：关系存储，记录完整历史执行轨迹（问题、任务、SQL、时间戳、重要度）；
4. **感知记忆（`PerceptualMemory`）**：独立向量存储，支持多模态与结构化感知片段。

### 两阶段召回：先扩大候选范围，再按作用域过滤并重新排序

`MemoryHub.recall()` 的执行逻辑如下：

```python
# 源码位置：app/core/memory/manager.py
async def recall(
    self,
    query: str,
    limit: int = 5,
    tenant_id: str = "default",
    user_id: Optional[str] = None,
) -> List[MemoryItem]:
    # 1. 物理初筛（3 倍超量召回）
    top_k = limit * 3
    storage = self._get_tenant_storage(tenant_id)

    # 并发召回（语义 + 感知 + 情景）
    recall_tasks = [
        self.semantic.recall(query, limit=top_k, tenant_id=tenant_id, storage=storage["vector"]),
        self.perceptual.recall(query, limit=top_k, tenant_id=tenant_id),
        self.episodic.recall_experience(query, limit=top_k, tenant_id=tenant_id, storage=storage["relational"]),
    ]
    results = await asyncio.gather(*recall_tasks)

    # 2. 用户级 Scope 隐私隔离（防止 A 用户的私有记忆混给 B 用户）
    all_candidates = self._filter_by_scope(
        [item for sublist in results for item in sublist],
        user_id=user_id,
    )

    # 3. 启发式混合精排（综合相关性、时效衰减、重要度等因子）
    return self._rerank_results(query, all_candidates, limit)
```

此外，`MemoryHub` 还集成了 **PII 敏感信息清洗（`pii_scrubber`）**、**记忆冲突仲裁（`memory_conflict_arbiter`）** 与 **后台定期清理（`start_periodic_gc(interval_seconds=3600)`，在 `app/main.py` 生命周期中自动启停）**，避免记忆库只进不出、越积越慢。

---

## 10.4 动手实验：离线验证经验写入校验与记忆管理

运行以下不调用大模型的单测，验证 `CONSOLIDATOR` 的写入校验拦截与 `MemoryHub` 的隔离检索：

```powershell
pytest tests/unit -k "consolidat or memory_hub or anti_poison" -o "addopts="
```

---

## 10.5 本章小结与思考题

写入前先判断本次执行是否成功，重新校验 SQL，并记录表结构版本。读取时再按使用范围过滤和排序，减少旧经验被用到错误场景的机会。

### 课后思考

1. 为什么在 `MemoryHub.recall()` 里要先做 **`limit * 3` 的超量召回**，然后再做 `_filter_by_scope` 和 `_rerank_results`？如果直接按 `limit` 召回再过滤，会出现什么问题？
2. 当 `CONSOLIDATOR` 检测到某条任务属于 `L2_MULTI_AGENT`（执行了多条 SQL）时，为什么选择“跳过单条 `ActionCache`，但仍然写入 `EpisodicMemory`”？

---

长期记忆管的是“历史办案经验”，而医保审计与法律推理还离不开外部条文——下一章拆解 **第 11 章：政策法规 RAG 混合检索与降级容灾**。

---

[返回学习路线](../README.md) · [经典场景与自测问题清单](../extra/classic-scenarios-and-questions.md)
