# HSA-Agent 2026 工业级架构升级蓝图

## 1. 背景与目标
为了将 HSA-Agent 从研发原型推进至**生产级医保审计 OS**，本方案采用先进的工业级智能体架构设计，重点解决目前系统存在的记忆碎片化、联表逻辑幻觉、以及复杂任务下的长上下文衰减问题。

### 核心目标：
*   **零幻觉联表**：通过 Neo4j 知识图谱锁定 32 张医保表的物理关联。
*   **毫秒级响应**：引入 Action-Cache（动作链缓存），对高频审计任务实现检索即响应。
*   **极简上下文**：实施 Working Memory TTL 管理，单次调用上下文压降 60%。

---

## 2. 升级后架构设计 (HSA Unified Memory Hub)

### 2.1 分层存储架构 (Layered Storage)
| 层次 | 物理载体 | 存储内容 | 生命周期 |
| :--- | :--- | :--- | :--- |
| **Working Memory** | Redis / Local Cache | 当前 Session 的 SQL 中间结果、临时状态 | 随 Session 销毁 (TTL) |
| **Episodic Memory** | SQLite + FAISS | 历史成功/失败的审计动作链（Action-Reasoning） | 永久 (支持加权检索) |
| **Semantic Memory** | Neo4j + Vector | 医保政策原文、32 表物理 Schema、实体血缘 | 永久 (离线更新) |

### 2.2 核心流程重构：知识召回链路
1.  **HyDE 推理增强**：Planner 收到请求后，先通过 HyDE 生成假设性审计路径。
2.  **双流检索**：
    *   **流 A (Vector)**：从语义记忆中获取相关的医保政策条款。
    *   **流 B (Graph)**：从 Neo4j 中提取该任务涉及的物理表及其 `JOIN` 关联关系。
3.  **记忆注入**：将检索结果压缩为 `schema_hint` 注入上下文。

---

## 3. 详细实施路线图 (2026 Q3-Q4)

### 阶段 1：记忆底座模块化 (Memory Decoupling)
*   **任务**：将 `app/core/memory.py` 拆分为 `storage/` 和 `types/` 目录。
*   **成果**：实现存储介质（Redis/FAISS）与业务逻辑（语义检索/情景回溯）的物理隔离。

### 阶段 2：知识图谱层接入 (Knowledge Graph Layer)
*   **任务**：初始化 `app/neo4j_manager.py`，录入 32 表核心关联。
*   **成果**：Agent 生成跨表 SQL 时，自动从图谱获取 `JOIN` 条件，消除 ID 关联错误。

### 阶段 3：观察者与自愈系统 (Observability & Resilience)
*   **任务**：建立 SQL 错误黑名单（Episodic Memory）。
*   **成果**：当 LLM 再次尝试生成曾导致报错的 SQL 逻辑时，系统自动拦截并强制修正提示词。

---

## 4. 工业化约束规范
*   **防御性优先**：所有字符串操作必须带 `or ""` 空值保护。
*   **Schema 强一致性**：严禁 AI 自行发明表名，所有物理对象必须经过 Semantic Layer 校验。
*   **审计溯源**：每一条生成的报告必须通过 Booster 挂接原始 SQL 证据链。

---

**制定者**：Antigravity (AI Coding Assistant)
**日期**：2026-05-15
**状态**：待评审 (Draft)
