# Embedding 选型实测、经验缓存防污染与 Planner 规划面试学习笔记

> **更新时间**：2026-12-14 01:22 (UTC+8)  
> 本文档沉淀自一次完整的源码走读、配置化改造、离线实测与防污染加固对话，所有结论、数据与修复均严格对齐当前仓库真实代码与实跑结果，用于面试前快速理解与复盘。
>
> 🔗 返回总索引：[docs/README.md](README.md) ｜ 关联深挖：[RECENT_INTERVIEW_QA_DEEP_DIVE.md](RECENT_INTERVIEW_QA_DEEP_DIVE.md#q8-重点标记待深挖planner-为什么要同时拆出-methodologybusiness_scope-和-tasks和下游怎么流转)

---

## 一、一句话理解 Embedding 在本项目里做什么

**Embedding（向量嵌入）= 把文字或图片转成一串“语义坐标”（数字向量），用来按“意思最像”而不是“字面一模一样”去检索。**

在 `argus-agent` 与 `rag-pdf-project` 两个关联项目中，目前主要干 5 件白话事：

| 业务场景 | 对应代码 | 大白话作用 |
| :--- | :--- | :--- |
| **1. 搜法规 / 搜 PDF 原文（最核心）** | [tool.py](../app/core/rag/tool.py) / [retriever.py](../../rag-pdf-project/python/rag/retriever.py) | 用户问“男的做妇科检查”，字面不重合也能召回“限女性使用”；再和 BM25/TF-IDF 关键词结果做 RRF 融合 |
| **2. 老问题直接复用历史 SQL** | [action_cache.py](../app/core/memory/action_cache.py) | 换个问法问相似问题时，相似度 ≥ `0.85` 且通过安全护栏，直接复用旧 SQL（省钱、秒回） |
| **3. 找最像的成功案例抄作业（Few-shot）** | [experience.py](../app/core/memory/experience.py) / [semantic_memory.py](../app/core/memory/semantic_memory.py) | 新任务进来先搜 1 个最像的成功案例塞进提示词当参考，降低写错 SQL 概率 |
| **4. 存图片、搜图片** | [perceptual.py](../app/core/memory/types/perceptual.py) | 使用 CLIP 模型（`CLIP_EMBED_MODEL`，默认 `clip-ViT-B-32`）编码图片资产 |
| **5. 提前把书切块算好向量存盘** | [chunk_and_ingest_corpus.py](../scripts/chunk_and_ingest_corpus.py) / [dense.py](../../rag-pdf-project/python/rag/dense.py) | 离线把法典/PDF 切块编码写入 FAISS、`dense.npy` 或 Milvus |

> [!TIP]
> **面试加分回答：Embedding 只用于语义召回吗？**
> 不止。除了语义召回，还能做 **① 毫秒级意图路由（Semantic Router）**、**② 院内非标名 ↔ 医保标准目录术语对齐**、**③ 语义去重与聚类**、**④ 离群异常检测**、**⑤ 评测语义相似度打分**。本项目 [model_manager.py](../app/infra/model_manager.py) 注释里原本预留了“嵌入式语义路由引擎”入口，但尚未接入业务路由层。

---

## 二、双项目 Embedding 对比与配置化改造

### 1. 改造前差异
- **`argus-agent`**：默认 `paraphrase-multilingual-MiniLM-L12-v2`（384 维），且在 `embedding.py`、`semantic_memory.py`、`model_manager.py`、`chunk_and_ingest_corpus.py` **4 处写死**，离线兜底也写死 `384` 维，不支持远程 `/embeddings` API。
- **`rag-pdf-project`**：统一收口在 [embedder.py](../../rag-pdf-project/python/rag/embedder.py)，默认 `BAAI/bge-small-zh-v1.5`（512 维，带查询指令前缀），支持 `RAG_EMBED_MODEL` / `RAG_EMBED_BASE_URL` 切换远程 OpenAI 兼容 API。
- **核心提醒**：两个模型维度与向量空间不同，**不能混用同一个索引**。

### 2. 已落地的配置化改造（零硬编码 + 共用环境变量）
- 新增环境变量模板：[.env.example](../.env.example)（`RAG_EMBED_MODEL`、`RAG_EMBED_BASE_URL`、`RAG_EMBED_API_KEY`、`RAG_EMBED_DIM`、`RAG_EMBED_TIMEOUT`、`CLIP_EMBED_MODEL`）。
- 收口统一引擎：[embedding.py](../app/core/memory/embedding.py)
  - 配置 `RAG_EMBED_BASE_URL` 时走 OpenAI 兼容 `/embeddings` 接口（`httpx`），异常平滑降级零向量；
  - 未配置时懒加载本地 `SentenceTransformer`；模型名含 `bge-` 时在 `embed_query` 自动拼接中文查询前缀并开启 `normalize_embeddings=True`；
  - 兜底维度改为动态推断（`RAG_EMBED_DIM` → 已加载模型维度 → 按模型名推断 `512/768/1024/384`）。
- 清理 3 处重复硬编码：统一复用 `embedding_engine` 单例（`semantic_memory.py`、`model_manager.py`、`chunk_and_ingest_corpus.py`）。
- 单测保障：[test_embedding_config.py](../tests/unit/memory/test_embedding_config.py)。

---

## 三、Embedding 模型离线选型实测（真实数据）

评测脚本：[benchmark_embedding_models.py](../scripts/benchmark_embedding_models.py)（基于 `official_chunks_preview.json` 的 21 条医保法规切片 + 12 道**口语化/同义改写**测试题，内存中隔离建库，不碰磁盘已有索引）。
完整输出：[scratch/embedding_benchmark.json](../scratch/embedding_benchmark.json)。

| 模型 | 维度 | Hit@1 | Hit@3 | Hit@5 | MRR | 建库耗时 (ms) | 单查耗时 (ms) |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `paraphrase-multilingual-MiniLM-L12-v2` | 384 | 83.3% | 91.7% | 91.7% | 0.8715 | 32409.1 | 72.7 |
| **`BAAI/bge-small-zh-v1.5`** | **512** | **83.3%** | **91.7%** | **100.0%** | **0.8917** | **19208.8** | **21.6** |
| `shibing624/text2vec-base-chinese` | 768 | 83.3% | 91.7% | 91.7% | 0.8715 | 39150.0 | 202.3 |

### 指标怎么看？
- **Hit@K**：前 K 条结果里是否包含真正需要的法规（RAG 最核心看 **Hit@5**，漏了大模型也没辙）。
- **MRR（平均倒数排名）**：排第 1 得 1.0，排第 2 得 0.5，越接近 1 说明正确法条排得越靠前。
- **单查耗时 (ms)**：用户每次提问把问题转成向量所需时间，直接影响首字延迟。

### 面试结论（维度大 ≠ 效果好）
- **`BAAI/bge-small-zh-v1.5` 精度与速度双第一**：Hit@5 达到 100%、MRR 最高，单查仅 21.6ms（比 `MiniLM-L12` 快 3.4 倍，比 `text2vec-base-chinese` 快 9.4 倍）。
- `shibing624/text2vec-base-chinese` 虽为 768 维，但在“分解/挂床住院（第二十五条）”与“责任人从业禁止（第二十七条）”上漂移至“第二十条 【经办违约处理】”，说明**领域检索专用微调（如 BGE）比盲目堆维度更关键**。
- 注：`BAAI/bge-base-zh-v1.5` 与 `BAAI/bge-m3` 本机未缓存且评测时网络无法直连 `hf-mirror.com`，可在有网环境或配 `RAG_EMBED_BASE_URL` 后重跑脚本补测：
  ```powershell
  python scripts/benchmark_embedding_models.py --models paraphrase-multilingual-MiniLM-L12-v2 BAAI/bge-small-zh-v1.5 BAAI/bge-base-zh-v1.5
  ```

---

## 四、经验缓存与 4 层长期记忆沉淀体系

### 1. 项目里的 4 处记忆/经验存储

| 层级 | 代码位置 | 存储介质 | 容量 / 淘汰规则 | 存什么 |
| :--- | :--- | :--- | :--- | :--- |
| **动作语义缓存** | [action_cache.py](../app/core/memory/action_cache.py) | `data/action_cache.json` + Redis（48h） | 上限 **500 条**，按 `(命中次数, 最近时间)` 淘汰最冷 | `question + sql + tasks + methodology + embedding + embedding_model + schema_hash + tenant_id`（**不存患者明细或查询结果行**） |
| **黄金经验池（Few-shot）** | [experience.py](../app/core/memory/experience.py) | `data/experience/pool.json` + FAISS/Milvus/Qdrant | 上限 **200 条**（保留最新 200 条） | `tasks（意图） → Golden SQL` |
| **情景记忆（Episodic）** | [consolidator_agent.py](../domains/hsa/agents/consolidator_agent.py) | 本地 SQLite（开发模式） | 无硬截断 | 完整审计过程（`tasks`、`sql`、`sql_history`、`methodology`、`importance=0.8`） |
| **认知语义记忆（旧版）** | [semantic_memory.py](../app/core/memory/semantic_memory.py) | `data/memory_v2/semantic` + Redis（72h） | 重要性 `>= 0.7` 准入 | 高价值审计事件文本，召回时叠加时间衰减 |

### 2. 什么是“临时文件原子替换防止写坏”？
直接 `open("action_cache.json", "w")` 写到一半崩溃或断电，会把文件写成半截坏 JSON。正确做法（见 [action_cache.py](../app/core/memory/action_cache.py#L106-L109)）：
1. 先把完整新内容写入临时文件 `action_cache.json.tmp.<pid>_<us>`；
2. 写完后再用 `os.replace(tmp_file, self.cache_file)` 一把替换。操作系统保证这一步要么瞬间完成、要么没发生，永不出现半截损坏文件。

### 3. 什么时候存？怎么清洗、分类与防污染？
- **触发时机**：① 审计主流程闭环后由 `consolidator_agent.consolidate(state)` 触发；② 工具/手动调用 `memory_hub.consolidate(key)`。
- **4 条闭环硬门槛**（必须同时满足）：有 `tasks`（检索钥匙）且有 `sql` / `sql_history` + 无 `error_log` + 查回非空真实数据 + `sql_validated is not False`。
- **任务复杂度分流**：单 SQL 闭环任务同时写 `experience_manager` + `action_cache` + `episodic`；**L2 多智能体协同或多 SQL 任务只写 `episodic`**，防止局部 SQL 污染单条缓存。
- **两道确定性门禁**：
  1. [consolidation_guard.py](../app/core/memory/consolidation_guard.py)：`sqlglot` AST 拦截空 SQL、临时表 `fqz_temp_*`、DDL/DML 注入、逻辑矛盾 `WHERE`。
  2. [admission_guard.py](../app/core/memory/admission_guard.py)：正则拦截 6 类长期记忆噪声（临时 TODO/进度、本地代码路径与 `def/class`、Git 记录、报错堆栈、环境变量密钥、提示词注入）。
- **`schema_hash` 指纹机制**：[schema_registry.py](../app/core/registry/schema_registry.py) 对已加载的 Schema 配置做 SHA-256 取前 12 位并**缓存在内存**（不每次查库重算），仅在配置 reload 时置空重算。**注意边界**：若数据库直接 `ALTER TABLE` 但未同步配置/重启，内存指纹不会自动察觉。

### 4. ⭐ 本次已修复的 3 个 `action_cache` 防污染护栏
代码位置：[action_cache.py](../app/core/memory/action_cache.py) ｜ 单测：[test_action_cache_safety.py](../tests/unit/memory/test_action_cache_safety.py)（12 passed）
1. **防跨时间窗错配串用**：新增 `_extract_time_constraints()`，L2 语义命中前校验提问与 SQL 中的年份/日期集合——问 **2025 年**时，即使向量相似度为 1.0，也不会误命中写死 **2024 年**的缓存 SQL。
2. **防 Embedding 模型切换静默失效/混算**：写入时记录 `embedding_model`，读取时遇到**同维度不同模型**或维度不一致则跳过，并打印一条汇总 `logger.warning`。
3. **租户隔离**：`save` / `search` / `evict` 增加可选 `tenant_id`（默认 `"default"` 兼容存量），内存匹配校验租户，Redis key 升级为 `action_cache:{tenant_id}:{question}`。

---

## 五、Planner 三级漏斗与 `methodology` / `business_scope` / `tasks`

### 1. 三级漏斗规划（[planner_agent.py](../domains/hsa/agents/planner_agent.py)）
1. **L1 语义动作缓存**（`evaluate_action_cache`）：命中同 `schema_hash` / `prompt_version` 历史路径直接复用。
2. **L2 固定关键词快速路由**（[routing_rules.yaml](../domains/hsa/configs/routing_rules.yaml) + [fast_route_matcher.py](../domains/hsa/skills/federated/fast_route_matcher.py)）：
   - `fuzzy_groups` 用的是最简单的 **Python 子串包含（`kw in text`）**，不要求连在一起；例如原题含 `男性` 和 `妇科用药`，就命中 `["男", "妇科"]` → 直接拼出 `"使用 audit_medical_rule 工具，规则ID: GENDER_CONFLICT"`（**零 LLM 消耗**）。
3. **L3 动态 LLM 规划**：前两关未命中时，调用大模型生成 `methodology` 与 `tasks[:3]`。

### 2. 三者区别（工地干活比喻）
- **`methodology`（施工方案 / 技术版）**：给下游写 SQL 的 Coder 看，写清表名、筛选条件与统计口径。
- **`business_scope`（客户说明书 / 业务版）**：给普通业务用户和领导看的报告第二章；若模型未单独输出，由 `sanitize_methodology_for_business()` 自动把 `fqz_*` 表名、`SUM/COUNT/GROUP BY` 替换成纯中文口径。
- **`tasks`（1-2-3 施工步骤）**：给 Coder 分步执行，同时作为黄金经验池的检索钥匙。

### 3. 输出长度三层控制 & 本次修复
- **第一层（软约束）**：[planner.yaml](../domains/hsa/configs/prompts/planner.yaml) 要求 `METHODOLOGY` 控制在 **150~250 字**、`TASKS` 为 **1~3 条**。
- **第二层（总预算）**：`max_tokens=600`。
- **第三层（兜底保护，本次已修复）**：
  - [planner_context_assembler.py](../domains/hsa/agents/planner_context_assembler.py)：将粗暴的 `methodology[:300]` 升级为 `_truncate_at_boundary(methodology, max_chars=300)`——未超长原样透传；超长时优先在句界（`。`、`；`、`;`、换行）处截断并记 `logger.warning`，防止把关键过滤条件劈成半截。
  - [planner_agent.py](../domains/hsa/agents/planner_agent.py)：由 `parse_planner_response` 切换回 `parse_planner_dual_response`，打通 `business_scope` 状态流。
  - 单测验证：[test_planner_boundary_truncation.py](../tests/unit/test_planner_boundary_truncation.py)（4 passed）& [test_industrial_semantic_governance.py](../tests/unit/reporting/test_industrial_semantic_governance.py)（7 passed）。

---

## 六、面试快问快答速查（考前 5 分钟版）

1. **怎么选 Embedding 模型？** → 不能只看维度和体感，要拿口语化改写题跑 Hit@5 / MRR / 延迟实测；本项目里 512 维 `bge-small-zh-v1.5` 全面胜过 384 维 `MiniLM-L12` 和 768 维 `text2vec-base-chinese`。
2. **缓存里存不存用户明细数据？** → 不存，只存“问题 + SQL + 向量 + 指纹”，命中后实时查库；但 L2 语义缓存必须防跨时间窗错配、同维度换模型混算和跨租户串用。
3. **JSON 缓存怎么防崩溃写坏？** → 先写临时文件再 `os.replace` 原子替换。
4. **`schema_hash` 每次查 SQL 都重算吗？** → 不会，首次算完缓存在内存，仅 Schema 配置重新加载时置空重算。
5. **Planner 为什么不让大模型直接写 SQL？** → 采用三级漏斗（缓存 → 规则 → LLM），复杂问题先产出受控的 `methodology`（技术口径）和 `tasks[:3]`（步骤），再交给 Coder 写 SQL，同时通过 `business_scope` 隔离内外口径。
6. **硬截断 `[:300]` 有什么坑？** → 可能劈断半句话；应以 Prompt 约束为主、`max_tokens` 控制总预算，代码兜底按句界截断并打 `warning` 日志。
