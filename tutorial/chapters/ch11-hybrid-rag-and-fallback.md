> 源码精读沿用旧编号。返回新主线 [第 13 章](../course/13.md)。示例使用合成数据，仅演示待核查线索。

# 第 11 章 政策法规 RAG 混合检索与降级容灾

> **本章学习目标**
> 1. 理解为什么只用向量检索在医保行政法规与民商事法条场景下容易出现“漏召回”和“条号对不上”。
> 2. 阅读 `app/core/rag/tool.py`，了解整条链路：并发查询扩写（MQE + HyDE）→ 多路 Dense + BM25 混合召回 → RRF 融合 → 可选 Rerank 与失败回退。
> 3. 理解低置信度时用要素抽取再召回一次的慢轨处理，以及它何时触发。

---

## 11.1 只用向量检索在法规场景的三个问题

把《医疗保障基金使用监督管理条例》等数万条行政法规切块放进向量库做 Top-K 相似度检索，会遇到三个典型问题：

1. **专有名词与精确条号失灵**：用户问“《医保基金监管条例》第三十八条怎么处罚”，或查询特定药品编码、ICD-10 编码时，Dense（稠密向量）检索容易把“第三十八条”和“第三十九条”算成几乎一样的相似度，不如传统词法检索（BM25）精准。
2. **口语提问与法规术语用词不同**：业务人员问的是“把一个住院拆成两次办入院算不算骗保”，而法规原文写的是“分解住院、挂床住院”。只靠原词做向量匹配，召回率偏低。
3. **外部 Rerank API 不稳定**：线上依赖外部精排接口时，一旦遇到超时或 429 限流，如果没有回退逻辑，整条检索链路就会失败。

Argus-Agent 在 `app/core/rag/tool.py` 中实现了混合检索：多路并发召回、每一步失败后可跳过、低置信度时再召回一次。

---

## 11.2 混合检索全链路

```mermaid
flowchart TD
    Q["用户原始检索问句"] --> EXP["1. _expand_retrieval_queries（并发扩写）\n原词 + MQE 多角度改写 + HyDE 假设文档\n（任一扩写异常则跳过，dict.fromkeys 去重）"]
    EXP --> COL["2. _collect_hybrid_candidates（并发混合召回）\n多路 Dense 向量召回 + BM25 词法召回"]
    COL --> FUSE["3. RRF 倒数排名融合（rrf_fuse_ranked_lists）\n+ 可选 Rerank API 精排（超时/报错退回 RRF 顺序）"]
    FUSE --> CHK{"4. 是否触发 _should_trigger_slow_rescue？\n（关闭 MQE/HyDE、启用精排且 Top-1 得分 < 0.15）"}
    CHK -->|否| OUT["返回法规上下文与引文台账"]
    CHK -->|是| RESCUE["5. _rescue_hits_with_legal_intents\n抽取法律/政策核心要素 → 再召回一次并重排"]
    RESCUE --> OUT
```

---

## 11.3 源码精读：`app/core/rag/tool.py` 的三个实现细节

### 1. 并发查询扩写与单路容错（`_expand_retrieval_queries`）

MQE（Multi-Query Expansion，多查询扩写）会根据原问题生成几种不同角度的问法；HyDE（Hypothetical Document Embeddings，假设文档嵌入）先让模型写一段假想的法规内容，再用这段内容去检索。如果把两者串行执行，延迟会翻倍；如果其中一路抛异常就让整个检索失败，又太脆弱。`tool.py` 的写法是：

```python
# 源码位置：app/core/rag/tool.py
expansion_tasks = []
if enable_mqe and mqe_queries is None:
    expansion_tasks.append(("mqe", generate_mqe_queries(query)))
if enable_hyde and not hyde_doc:
    expansion_tasks.append(("hyde", generate_hyde_document(query)))
if expansion_tasks:
    task_results = await asyncio.gather(
        *(coro for _, coro in expansion_tasks),
        return_exceptions=True,
    )
    for (kind, _), res in zip(expansion_tasks, task_results):
        if isinstance(res, Exception):
            logger.warning(f"⚠️ [RAGTool] {kind.upper()} 扩展异常降级: {res}")
            continue
        if kind == "mqe" and res:
            expansions.extend(res)
        elif kind == "hyde" and res:
            expansions.append(res)

return list(dict.fromkeys(expansions))
```

同时注意参数里的 `mqe_queries` 和 `hyde_doc` 守卫：如果上游已经生成过扩写结果，这里不会重复生成（项目曾排查过“双重 HyDE 重复调用”的问题）。

### 2. 多路 Dense 与 BM25 并发采集（`_collect_hybrid_candidates`）

扩写后的每条查询都先经 `preprocess_markdown_for_embedding` 清理 Markdown 噪音，然后把所有 Dense 向量查询与 BM25 词法检索打包进同一个 `asyncio.gather(..., return_exceptions=True)` 中并发执行。如果后端提供 `search_bm25`，就对全量语料做一次词法检索；否则回退到在候选池上调用 `bm25_rank_hits`。如果某一路 Dense 或 BM25 异常，代码会记录 warning 并跳过，其余路径的召回结果继续汇总，再通过 **RRF（Reciprocal Rank Fusion，倒数排名融合）** 消除不同打分体系的量纲差异。RRF 公式为 `sum(1 / (k + rank_i))`，默认 `k=60`。

如果最终只有一路结果（例如只开了一路召回），代码会直接截取该列表，不经过 RRF。

### 3. 低置信度时再召回一次（`_should_trigger_slow_rescue`）

这是混合检索里的“快轨 / 慢轨”设计：

- 常规检索走快轨（原词 + 扩写 + RRF + Rerank），多数请求一次就能拿到较高分的法条；
- 当调用方关闭了 MQE 和 HyDE（只走原词快轨）、启用了精排，且 Top-1 归一化得分落入低置信区间（默认 `0.0 <= score < 0.15`，可通过 `RERANK_SLOW_FALLBACK_THRESHOLD` 调节）时，才触发**一次**慢轨处理 `_rescue_hits_with_legal_intents`：抽取提问中的核心法律/政策检索要素，重新发起一次混合召回与重排。

```python
# 源码位置：app/core/rag/tool.py
def _should_trigger_slow_rescue(hits: List[Any], use_rerank_api: bool, auto_slow_fallback: bool) -> bool:
    if not (use_rerank_api and auto_slow_fallback and hits):
        return False
    raw_score = _get_item_metadata(hits[0]).get("rerank_score")
    if raw_score is None:
        return False
    score = float(raw_score)
    threshold = float(os.getenv("RERANK_SLOW_FALLBACK_THRESHOLD", "0.15"))
    return 0.0 <= score <= 1.0 and score < threshold
```

调用处在 `retrieve_hybrid_expanded_hits` 中，触发条件是 `not (enable_mqe or enable_hyde)`：默认开启 MQE/HyDE 时不会走这条慢轨，避免在已有扩写的情况下重复调用模型。如果要素抽取或二次召回失败，函数返回 `None`，保留快轨结果。

另外还有 `_should_skip_remote_rerank`：当查询里同时出现了精确法名和条号，且 Top-1 候选正好同时匹配这两项时，跳过远程 Rerank，直接使用当前顺序。

---

## 11.4 动手实验：离线验证混合检索与 RRF / 回退逻辑

运行以下不调用大模型的单元测试，验证查询扩写容错、BM25+RRF 融合与低分慢轨逻辑：

```powershell
pytest tests/unit -k "rag or rrf or rerank or hyde" -o "addopts="
```

如果对项目在法规库重建、Embedding 维度（384/512/768）对比与双重 HyDE 排查中的记录感兴趣，可以延伸阅读：

- `docs/RAG_MQE_HYDE_DEBUGGING_AND_INTERVIEW_NOTES.md`
- `docs/EMBEDDING_AND_RAG_EVAL_INTERVIEW_NOTES.md`

---

## 11.5 本章小结与思考题

生产级 RAG 的重点不是“换一个更大的 Embedding 模型”，而是**多路互补（Dense 懂语义 + BM25 认精确词条）+ 每一环失败后可跳过 + 低分时再召回一次**。需要注意：目前某一路失败的记录只落在日志里，返回结果中没有结构化的“本次缺少某一路”的状态字段。

### 课后思考

1. 为什么把 Dense 向量分和 BM25 词法分做融合时，通常采用 **RRF（基于排名的倒数融合）**，而不是直接把两者的原始分数相加？
2. 为什么 `_should_trigger_slow_rescue` 要限制为**“单次”**再召回，而不是循环执行直到分数高于 0.15？

---

业务主干、安全检查、记忆和 RAG 都已介绍完毕，最后一块基础设施拼图在哪里？下一章拆解 **第 12 章：模型端点管理、生命周期与日志与请求追踪**。

---

[返回学习路线](../README.md) · [经典场景与自测问题清单](../extra/classic-scenarios-and-questions.md)
