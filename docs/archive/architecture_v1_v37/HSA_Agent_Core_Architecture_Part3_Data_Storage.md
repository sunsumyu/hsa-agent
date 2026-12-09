# HSA-Agent 核心架构与深度技术白皮书 (Part 3: 存储引擎与访问数据流)

> **版本:** V3.0 (Enterprise Edition)
> **密级:** 内部核心开发参考
> **摘要:** 本篇专注于系统的“数据底座”与“访问流”，详述业务侧的 ClickHouse/Neo4j 存储方案，以及 Agent 记忆中枢的 FAISS/Redis 向量与热点缓存持久化逻辑。

---

## 1. 宏观存储架构矩阵 (Storage Architecture Matrix)

HSA-Agent 是一个异构多模态系统，数据存储按 **生命周期** 与 **数据结构** 被严格划分至不同的物理引擎：

| 数据类别 | 物理存储引擎 | 存储内容 | 特点与用途 |
| :--- | :--- | :--- | :--- |
| **业务流控数据** | **ClickHouse** (OLAP) | 医保结算流水 (`fqz_gz_jzsj_all_ql`) | 18GB+ 宽表，列式存储。负责百亿级数据的毫秒级聚合（SUM/COUNT）。 |
| **图谱关系数据** | **Neo4j** (Graph) | 患者、医院、手机号之间的拓扑图 | 用于发现团伙欺诈、共用号码等隐藏在层级嵌套下的黑产链。 |
| **长期认知记忆** | **FAISS** + **JSON** | 成功的审计 SQL 经验、行业规则 | 本地化运行，极低延迟。按需序列化至 `data/memory_v2/` 目录下。 |
| **高频动作缓存** | **Redis** (K-V) | `Action Cache` (动作链)、状态同步 | 分布式锁与缓存层，保障多 Agent 容器并发时状态不丢失。 |
| **持久化配置** | **SQLite** (RDBMS) | 接入点状态、长效熔断记录 | 记录 LLM 节点的失败次数和稳定性。支持配置热重载。 |

---

## 2. 认知记忆是怎么存的？(Memory Persistence)

在系统目录中，记忆数据主要持久化在 `data/` 目录和 Redis 中。

### 2.1 Episodic / Semantic Memory (长效向量记忆)
在 `app/semantic_memory.py` 中，记忆并未交给外部如 Pinecone 这类云端向量库，而是实现了彻底的 **Local Embedding (本地嵌入)**。

**存储流程：**
1. **触发固化**：在任务执行成功后，`ConsolidatorAgent` 会将用户输入、成功执行的 SQL 以及思考的方法论打包为一个 `Document` 对象。
2. **向量化**：调用本地模型（如 `paraphrase-multilingual-MiniLM-L12-v2`）计算 384 维度的浮点数向量。
3. **FAISS 序列化落地**：
   - 如果是首次写入，系统调用 `FAISS.from_documents`。
   - 随后通过 `vector_store.save_local("data/memory_v2/semantic")` 将向量数据和 payload 序列化为 `index.faiss`（向量索引）和 `index.pkl`（原始文本与 Metadata 数据）双文件结构。
4. **旁路同步**：同时，将这组数据的文本直接序列化为 JSON，调用 `redis_manager.set_cache` 注入 Redis。

### 2.2 Action Cache (静态动作链缓存)
为了在 L0 级别拦截，系统维护了 `data/action_cache.json`。
**存储流程：**
- 当收到 `save(question, sql, tasks, methodology)` 请求时，Python 读取现有的 JSON 数组，追加新的字典对象（携带时间戳和嵌入向量）。
- 然后全量覆写 `data/action_cache.json`，同时在内存中更新 `self.lookup` 字典索引。

---

## 3. 查询时的全链路数据访问流程 (Retrieval Flow)

当用户输入问题（例：`"统计一下同日内既看了骨科又看了康复科的异常患者及总费用"`）时，系统是如何在茫茫数据海中捞针的？

### 步骤一：L0/L1 动作压缩匹配 (Action Cache Retrieval)
请求进入 Planner 节点前，系统截获问题。
1. **L0 内存 O(1) 访问**：在 Python 的 `self.lookup` 字典中搜索精确的 KEY。如果曾有字面一模一样的问题被成功解决过，直接提取 `sql` 和 `methodology` 并 **跳过所有后续流程（不调 LLM，甚至不调 FAISS）**。
2. **L1 Redis 穿透**：通过 MD5 或裁剪后的字符前往 Redis 进行键值对反查 `GET action_cache:{query}`。

### 步骤二：L2 混合认知召回 (Cognitive RAG Retrieval)
如果未命中动作缓存，请求正式进入 `PlannerAgent`。此时系统会并发访问不同的知识库：
1. **提取本体 (Neo4j 结构访问)**：发送 `CALL db.labels()` 获取图数据库当前的实体规范。
2. **检索语义与避坑指南 (Semantic / FAISS)**：
   - 加载 `data/memory_v2/semantic/index.faiss` 进内存。
   - 对当前问题进行向量化。
   - 走 L2 余弦距离比对，提取 K=2 条最相关的审计规则。
3. **整合进入提示词**：所有提取到的文本，会作为 `experiences` 和 `ontology` 参数，通过模板渲染进 `PLANNER_PROMPT` 中提交给 LLM。

### 步骤三：底层业务引擎的物理查询 (Physical Execution Flow)
Agent 生成 SQL/Cypher 后，如何安全、高效地获取到底层真实数据？
1. **SQL 注入与脱壳**：工具接收到 JSON 格式的请求 `execute_audit_sql(sql="SELECT...")`。
2. **安全网关 (AST 分析层)**：数据请求并未直接发往数据库！`SQLGuardian` 对 SQL 进行词法分析和 AST 解析，**读取配置的表黑白名单，进行对撞拦截**。如果没带时间索引，或者尝试修改数据，请求会直接在 Python 内存级被弹回，绝不会浪费任何物理算力。
3. **联邦查询侧载访问 (Neo4j -> ClickHouse)** (最核心的创新流)：
   - **(a) Neo4j 查询**：使用 Bolt 协议连入 Neo4j，通过 Cypher 查出可疑的团伙患者 ID。结果缓存在 Python 内存中（`records` 对象）。
   - **(b) ClickHouse 临时建表**：为了避免把千万级的 ID 传给 LLM（会爆 Token），系统在 ClickHouse 端立刻下发 `CREATE TABLE fqz_temp_sl_xxx ENGINE=Memory`。
   - **(c) 数据对倒 (Data Pipeline)**：Python 使用批处理将刚才查出的 ID 列表高速 `INSERT` 进 ClickHouse 内存表。
   - **(d) 最终聚合**：LLM 收到“临时表名”后，生成一条 `JOIN fqz_temp_sl_xxx` 的关联查询。ClickHouse 在底层进行高速跨表列式扫描，最终吐出几条高度提炼的汇总数据。

### 步骤四：结果清洗与返回
ClickHouse 返回的原始结果集到达 Python 后：
- **脱敏层 (Sanitizer)**：遍历所有的 String 字段，执行掩码处理。
- **渲染层 (Report Renderer)**：将字典形式的结果集合并成 Markdown 表格，连同执行的 SQL 证据链一起返回给最终用户。

---
*文档版本: V3.0 (Part 3)*
*编写目的: 深度剖析医疗审计系统的多模态存储底座与跨引擎数据流转链路*
