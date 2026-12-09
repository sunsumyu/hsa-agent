# HSA-Agent 核心架构与深度技术白皮书 (Part 2: 深度技术组件解析)

> **版本:** V3.0 (Enterprise Edition)
> **密级:** 内部核心开发参考
> **摘要:** 本篇作为架构白皮书的下半部分，将深入剖析 HSA-Agent 的底层支撑组件，包括本地嵌入式认知引擎、确定性字段知识图谱，以及工业级大模型算力池路由网关。

---

## 9. 认知记忆系统深潜 (Cognitive Memory Deep Dive)

HSA-Agent 摆脱了传统的“金鱼记忆”模式，构建了带有时间衰减因子和 L0/L1/L2 多级缓存机制的智能记忆中枢 (`app/semantic_memory.py`)。

### 9.1 三级缓存架构与本地嵌入引擎
为了保障数据隐私和降低 Token 成本，记忆系统采用完全本地化的轻量级模型 (`paraphrase-multilingual-MiniLM-L12-v2`) 进行向量化，无需请求公网 API。

- **L0 内存精确命中字典 (Dict Lookup)**：
  在 `ActionCacheManager` 中，首先通过 `self.lookup` 进行 O(1) 的纯文本精确匹配。这能以纳秒级速度解决高频重复审计任务。
- **L1 Redis 分布式热点缓存**：
  如果 L0 未命中，查询会穿透至 Redis (`redis_manager`)。成功的审计策略会被 JSON 化并设置 48 小时 TTL（生存时间）。通过 `action_cache:{query}` 键，多节点 Agent 实例可以共享同一个热点缓存池。
- **L2 FAISS 向量知识库**：
  只有当 L0 与 L1 均未命中时，才会使用本地小模型进行向量编码，并在 FAISS 本地向量库中进行余弦相似度检索。

### 9.2 时间衰减因子 (Recency Bias)
在长效记忆（Expert Knowledge）召回时，不仅看语义相似度，还引入了随时间衰减的权重因子。
- **算法公式**：`Final_Score = Similarity * exp(-decay_rate * days_passed)`
- **业务意义**：医疗审计政策（如“两病门诊报销标准”）随年份不断变化。通过时间衰减因子，系统在遇到相同问题时，会优先召回 **时间戳更新** 的经验，避免因沿用过期政策导致误判。

---

## 10. 确定性字段知识图谱 (Field Knowledge Graph)

传统的 RAG 系统依赖于大模型的“模糊泛化”来对齐字段，但在金融与医疗系统中，字段对齐容不得半分差错（例如：`hosp_code` 和 `fixmedins_code` 差之毫厘谬以千里）。为此，`app/neo4j_manager.py` 实现了双轨制的医疗知识网络。

### 10.1 意图扩展树 (Intent Expansion)
为了防止 LLM 在拆解任务时产生语义丢失，系统硬编码了高风险医疗关联图谱。
- 当用户询问“核查妇科情况”时，系统会在 Planner 阶段自动将意图扩展为 `["妇科门诊", "妇科病房", "阴道镜检查", "宫颈刮片", "附件切除", "子宫肌瘤", "产科关联项"]`。这使得 LLM 能扫描到更隐蔽的违规线索。

### 10.2 内存级确定性对齐 (Field Alias Registry)
系统维护了严格的 `FIELD_ALIAS_REGISTRY` 注册表，将诸如“医疗总费用”、“金额”、“fee_amt”统一锚定为底层物理字段 `medfee_sumamt`。
当 `SQLGuardian` (位于 `app/security.py`) 捕获到 LLM 生成的 SQL 时：
1. **AS 别名保护**：采用精确的正则匹配，保护 `SUM(...) AS fee_amt` 这种合法的人工别名。
2. **强制替换**：一旦发现 `WHERE fee_amt > 1000` 这种违规使用，会触发 `FieldKG.sanitize_sql`，在毫秒级将非标准字段强制纠正为物理真实字段。

### 10.3 联邦侧载机制 (Federated Sideloading)
当面对诸如“查出共用同一个手机号的团伙，并汇总他们的医保报销总额”这类跨域任务时，Agent 会调用 `federated_graph_sideloader` 工具：
1. 首先执行 `Cypher` 语句进入 **Neo4j 图数据库** 查询团伙关系，提取嫌疑人的 `psn_no` 列表。
2. Python 底层自动拦截这些 ID，并使用 `INSERT INTO fqz_temp_sl_xxx ENGINE = Memory` 在 **ClickHouse** 内存中动态创建临时表。
3. 随后，Agent 会收到引导指令，使用 `INNER JOIN` 关联该临时表，直接在 ClickHouse 中完成高并发数值聚合，打破了图数据库不擅长大规模聚合计算、关系库不擅长深度路径查找的僵局。

---

## 11. 分布式算力池与配额治理 (Endpoint Pool Manager)

由于系统会在短时间内并发成百上千个 Sub-Agent（子智能体）去执行核查，单一 LLM API 极易触发 `429 Too Many Requests`。`app/endpoint_pool_manager.py` 构建了工业级的路由与配额系统。

### 11.1 增量元数据同步机制
算力节点信息存放在 `configs/endpoint_pools.json` 中。启动时，系统会计算文件的 MD5 哈希，如果发现配置更新，会无缝通过 SQLite 进行增量数据库同步（`INSERT OR REPLACE`），保障各个进程间的状态一致性。

### 11.2 家族路由与额度平滑策略
当需要请求模型时，系统并不会盲目轮询，而是依据动态评分进行最优解分配。
- **健康度 (Stability)**：过去 100 次调用的成功率。
- **额度系数 (Quota Factor)**：如果一个 API Key 的剩余额度（Usage/Quota）跌破 20%，系统会将其权重骤降至 30%；跌破 5% 则降至 5%。通过“平滑泄流”，防止突然撞线阻断服务。
- **家族绑定 (Family Group)**：同属于 `gpt-4o` 家族的多个备用 Key 会被归入同一 Family。系统倾向于 **先跨 Key 调度，再跨平台模型调度**。如果整个 GPT 家族池耗尽，会自动降级至 `fallback_pool`（如 Claude 或 Gemini）。

### 11.3 梯级熔断 (Circuit Breaker)
当调用模型抛出异常时，触发自适应熔断：
- 如果是常规网络波动，节点被封禁 60 秒（短效观察期）。
- 如果明确抛出包含 `429, quota, rate, 流量控制` 关键字的限流错误，该节点将触发长效熔断，被关入冷宫 **7200 秒 (2 小时)**。在此期间，流量自动转接给次优节点。一旦恢复期满且测试成功，系统会输出 `[节点复活]` 日志解除封禁。

---
*文档版本: V3.0 (Part 2)*
*编写目的: 深度剖析医疗审计多智能体系统底层组件工作机制*
