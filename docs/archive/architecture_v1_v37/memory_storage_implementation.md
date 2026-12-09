# HSA-Agent 记忆存储实现深度解析

本文档旨在回答“记忆到底是怎么存的”以及“语义指纹如何生成”的核心技术细节。

## 1. 记忆存储实例拆解 (Scenario: 案例驱动)

假设审计员提问：**“核查张三在 2024 年是否存在重复收费？”**

### 第一阶段：短期记忆 (Working Memory)
*   **存储位置**：LangGraph 运行态 State
*   **生命周期**：会话级 (Session-level)
*   **内容示例**：
    ```json
    {
      "messages": [{"role": "user", "content": "..."}],
      "execution_trace": ["Planner: 提取规则ID", "Coder: 生成SQL..."],
      "raw_data": "[{'item_name': '诊查费', 'count': 2}]"
    }
    ```

### 第二阶段：L1 热点记忆 (Semantic Cache)
*   **存储位置**：**Redis (Distributed)**
*   **指纹生成**：`hash(normalize(question))` + **Vector Embedding**
*   **内容示例**：
    *   **Key**: `hsa:cache:sql:张三_2024_重复收费`
    *   **Value**: `SELECT * FROM fqz_fymx WHERE name='张三' AND ...`
*   **效果**：当下一个审计员问“张三去年多交钱了没？”时，通过**向量相似度比对**（距离 < 0.1），直接从 Redis 提取该 SQL。

### 第三阶段：L2 长期记忆 (Experience Bank)
*   **存储位置**：**Local Disk (FAISS Index: data/memory_v2/semantic/)**
*   **固化逻辑**：仅当审计发现金额 > 10,000 元或 SQL 复杂度高时触发。
*   **内容示例**：
    *   **索引**: 问题的向量特征。
    *   **载荷 (Payload)**：`{"methodology": "多维度对撞法", "sql_template": "..."}`

---

## 2. 语义指纹技术原理 (Fingerprint Logic)

我们如何保证“换个说法”也能搜到同一个结果？

### 步骤 A：文本归一化
在计算指纹前，执行正则过滤：
1.  移除所有停用词（的、了、吗、请）。
2.  统一时间格式（2024年 -> 2024）。
3.  繁简转换。

### 步骤 B：向量投影 (Vector Projection)
使用 **Embedding 引擎** 将文本映射到高维几何空间：
*   **意图 A**：“张三重复收费” ➔ 坐标 (1, 1)
*   **意图 B**：“张三被多扣钱了” ➔ 坐标 (1.1, 0.9)
*   **计算**：计算 A 与 B 的 **Cosine Similarity（余弦相似度）**。
*   **阈值拦截**：在我们的 `sql_cache_manager.search` 中，阈值设为 **0.85**。得分高于此值，即视为“指纹命中”。

---

## 3. 存储技术对比 (学术原型 vs 生产级)

| 维度 | 学术原型设计 | **HSA-Agent 生产级实现** |
| :--- | :--- | :--- |
| **设计核心** | 模仿人类认知的四类分法 | **多级性能分层 (Multi-tier)** |
| **持久化** | 主要是本地 JSON 存储 | **Redis(热) + FAISS(冷) + Neo4j(硬)** |
| **指纹校验** | 简单的向量检索 | **归一化 + 语义对撞 + 物理熔断** |

---
*Last Updated: 2026-05-14*
