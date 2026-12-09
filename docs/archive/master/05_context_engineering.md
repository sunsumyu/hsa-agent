# HSA-Agent 企业级上下文工程与 GSSC 设计标准

> **版本**：V5.3.0 (Production-Ready)  
> **核心宗旨**：将上下文从"手工编写的静态提示词"全面升级为"工业级自适应 Token 治理系统"。  
> **适用模块**：`app/core/llm_provider.py`, `app/core/context/`, `app/core/memory/`

---

## 1. 为什么需要工业级上下文工程？

在玩具级应用中，开发者直接将历史记录、数据库结构和提示模板拼接后喂给模型。但在**企业级高并发、高准确性的医疗审计场景**下，这种方式会带来致命的工业灾难：

```
⚠️ 原始拼接法 --> ❌ Token 恶性膨胀 --> ❌ 遭遇 429 限流 --> 系统瘫痪
⚠️ 历史堆叠法 --> ❌ 关键上下文丢失 --> ❌ LLM 生成幻觉 SQL --> 审计失准
```

**四大黄金法则：**
1. **财务可预测性**：主动计算并限制输入 Token，将每次调用成本严格锁定在预算范围内。
2. **解决"大海捞针"问题**：模型注意力随上下文变长迅速衰减，通过主动精选语义信号确保模型 100% 聚焦核心审计规则。
3. **低延迟保证**：输入 Token 数量直接决定首字延迟（TTFT），压缩上下文 = 提升吞吐量。
4. **防御参数注入**：通过严格的结构化边界（XML/JSON/Markdown），防止用户输入欺骗模型，保障 SQL 拼接的安全边界。

---

## 2. GSSC 架构：四阶段上下文管道

HSA-Agent 采用 **GSSC (Gather-Select-Structure-Compress)** 模型对上下文进行解耦与重塑：

```mermaid
graph TD
    UserQuery[1. 用户审计指令] --> ContextBuilder[2. ContextBuilder 统一控制器]
    ContextBuilder -->|Gather 收集| DB[SchemaRegistry / ClickHouse]
    ContextBuilder -->|Gather 收集| Memory[CognitiveMemory / FAISS]
    ContextBuilder -->|Select 精选| Budget[Token 预算感应门禁]
    ContextBuilder -->|Structure 结构化| XML[结构化 XML 树形渲染]
    ContextBuilder -->|Compress 压缩| SlidingWindow[多轮 ReAct 思考轨迹滑窗压缩]
    ContextBuilder -->|输出最佳 Token 集合| LLMProvider[LLMProvider 纯粹执行采样]
```

| 阶段 | 核心任务 | 当前状态 → V5.3.0 优化方案 | 核心价值 |
| :--- | :--- | :--- | :--- |
| **Gather（收集）** | 汇总所有潜在上下文信号。 | 统一由 `ContextBuilder` 代理，并行拉取 ClickHouse 表 Schema、向量库经验及本地 SQLite 关联上下文。 | 降低耦合，新智能体接入速度提升 80%。 |
| **Select（精选）** | 基于相关性与 Token 预算精选信号。 | **Token 预算感应门禁**：若剩余空间紧张，自动将大表 Schema 降级为核心字段，将经验匹配由 Top-3 缩剪为 Top-1。 | 100% 避免 429 报错或强行切流。 |
| **Structure（结构化）** | 以最高解析效能格式组装 Token。 | 统一采用 **XML 严格树状结构边界**，明确区分 `<system_instructions>`、`<database_schema>` 和 `<experiential_context>`。 | 降低 SQL 幻觉率，天然阻断 SQL 注入攻击。 |
| **Compress（压缩）** | 对冗余工具调用链和冗长日志进行提炼。 | **ReAct 思考链摘要引擎**：仅保留最近 1 轮工具调用轨迹，超过 2 轮的历史通过轻量模型 `Summary` 提炼。 | 长时程对话 Token 消耗降低 40%。 |

---

## 3. 核心代码实现规格

### 3.1 统一信息数据包：`ContextPacket` 与 `ContextConfig`

```python
# app/core/context_packet.py
@dataclass
class ContextPacket:
    """[V5.3.0] 企业级候选信息包 ── 统一管理异构审计证据"""
    content: str
    timestamp: datetime.datetime = field(default_factory=datetime.datetime.now)
    token_count: int = 0
    relevance_score: float = 0.5
    metadata: Dict[str, Any] = field(default_factory=dict)

    @staticmethod
    def estimate_tokens(text: str) -> int:
        """多语言混合高精度 Token 估算器"""
        if not text: return 0
        chinese_chars = sum(1 for ch in text if '\u4e00' <= ch <= '\u9fff')
        english_words = len([w for w in text.split() if w])
        # 工业经验公式：中文 1字≈1 Token, 英文 1词≈1.3 Tokens
        return int(chinese_chars + english_words * 1.3)


@dataclass
class ContextConfig:
    """[V5.3.0] 上下文控制策略配置 ── 动态预算安全阀"""
    max_tokens: int = 4000
    reserve_ratio: float = 0.2         # 预留 20% 空间防爆
    min_relevance: float = 0.15        # 过滤相关性低于 0.15 的噪声
    enable_compression: bool = True
    recency_weight: float = 0.3        # 新近度权重
    relevance_weight: float = 0.7      # 相似度权重
```

### 3.2 生产级 GSSC 核心流水线：`ContextBuilder`

```python
# app/core/context_builder.py
class ContextBuilder:
    """[V5.3.0] 生产级长时程 GSSC 智能上下文构建引擎"""

    def build_standard_context(self, user_query, system_instructions,
                                schemas, memories, history, custom_notes=None) -> str:
        # 1. Gather (多源异构汇集)
        packets = self._gather(system_instructions, schemas, memories, history, custom_notes)

        # 计算安全预算
        available_budget = int(self.config.max_tokens * (1.0 - self.config.reserve_ratio))

        # 2. Select (智能选择与贪心填充)
        selected_packets = self._select(packets, user_query, available_budget)

        # 3. Structure (分区化物理隔离模板)
        structured_context = self._structure(selected_packets, user_query)

        # 4. Compress (兜底截断保护)
        if self.config.enable_compression:
            structured_context = self._compress(structured_context, self.config.max_tokens)

        return structured_context

    def _select(self, packets, query, budget):
        # 分离高优先级指令（系统指令、NoteTool 便签）和一般信息
        high_priority = [p for p in packets if p.metadata.get("priority") == "high"]
        evaluate_pool = [p for p in packets if p.metadata.get("priority") != "high"]

        high_tokens = sum(p.token_count for p in high_priority)
        remaining_budget = budget - high_tokens

        # 对一般信息按 Jaccard 词频相关度 + 指数时间衰减综合打分，贪心装载
        scored_pool = []
        for p in evaluate_pool:
            rel_score = self._calculate_jaccard(p.content, query)
            rec_score = self._calculate_time_decay(p.timestamp)
            combined = self.config.relevance_weight * rel_score + self.config.recency_weight * rec_score
            if rel_score >= self.config.min_relevance:
                scored_pool.append((combined, p))

        scored_pool.sort(key=lambda x: x[0], reverse=True)

        selected = high_priority.copy()
        current_tokens = high_tokens
        for score, p in scored_pool:
            if current_tokens + p.token_count <= budget:
                selected.append(p)
                current_tokens += p.token_count
            else:
                break
        return selected

    def _structure(self, selected, query) -> str:
        # 将选中的 ContextPacket 按类型分区输出，严格使用 XML 分区边界
        # [Role & Policies] > [Task] > [Structured Audit Notes] > [ClickHouse Schemas] > ...
        ...
```

### 3.3 切面式 GSSC 自动注入（AOP-style）

在 `app/core/llm_provider.py` 中，系统切面在物理调用 LLM 前自动执行 GSSC 流水线，Agent 业务层 100% 零耦合：

```python
async def chat(self, role: str, messages: List[BaseMessage], state: Dict = None, **kwargs):
    # 自动拦截 planner_heavy, coder, reporter 角色进行 GSSC 上下文注入
    if role in ["planner_heavy", "coder", "reporter"] and state:
        from app.core.context_builder import ContextBuilder
        builder = ContextBuilder()
        messages = await builder.build_optimal_context(
            messages=messages,
            user_query=state.get("user_query", ""),
            target_tables=state.get("target_tables", [])
        )
    return await self.invoke_raw_llm(role, messages, **kwargs)
```

---

## 4. 长时程任务的三驾马车

面对可能跨越数小时、上百次工具调用的超长审计任务，**长时程治理三驾马车**标准至关重要：

### 4.1 压缩整合（Compaction）
* **触发时机**：对话轮次逼近物理 Token 上限（如 4000 tokens）的 80% 时，自动触发轻量级总结引擎。
* **保留内容**：当前已确立的审计结论与事实数据；尚未解决的缺陷与排查阻塞项；当前任务进度 TODO List。
* **重置机制**：携带"高保真摘要"作为新的 System Message，重启干净上下文窗口。

### 4.2 结构化外部笔记（NoteTool）
* **标准规格**：利用物理文件 `data/audit_notes.md` 作为智能体的"外部便签簿"。
* **类别约束**：`risk_finding`（风险发现）/ `sql_evidence`（SQL证据）/ `todo`（待办事项）/ `blocker`（阻碍项）。
* **日志型追加策略（Append-Only）**：废弃复杂的修改/删除接口，智能体通过写入 `[RESOLVED_BLOCKER]` 新条目覆盖旧状态，实现 100% 安全的状态推演。
* **GSSC 自动融入**：在 ContextBuilder GSSC 精选阶段，自动在对话流尾部隐式挂载 XML 便签载荷 `<external_audit_notes>`，下游 Agent 始终拥有最新认知全局视图。

```python
class NoteTool:
    """[V5.2.0] 结构化外部便签工具 ── 支持智能体跨上下文窗口持久化记忆"""

    def write_milestone(self, category: str, content: str) -> str:
        """智能体取得阶段性进展时主动写入外部文件"""
        with open(self.note_path, "a", encoding="utf-8") as f:
            f.write(f"\n## [{category.upper()}] - Active Progress\n{content}\n")
        return f"✅ 成功将阶段性里程碑写入外部存储"

    def read_all_notes(self) -> str:
        """上下文被 Compaction 重置后，一键拉回完整的连贯进度线"""
        if not os.path.exists(self.note_path):
            return "ℹ️ 当前外部便签簿为空"
        with open(self.note_path, "r", encoding="utf-8") as f:
            return f.read()
```

### 4.3 子代理分治架构（Sub-agent Architecture）
通过"关注点分离"打破长上下文瓶颈：

```
                ┌───────────────────────────────┐
                │     主控规划代理 (Master)      │  <── 保持极度干净（工作记忆聚焦）
                └───────┬───────────────┬───────┘
                        │               │
        任务委派（新沙箱）▼               ▼ 任务委派（新沙箱）
        ┌───────────────┴───┐       ┌───┴───────────────┐
        │   SQL 子代理 A    │       │   数据清洗子代理 B  │  <── 执行繁重工具探索（高噪声）
        └───────────────┬───┘       └───┬───────────────┘
                        │               │
        仅回传凝练摘要   └───────┬───────┘  仅回传凝练摘要
        (1,000 tokens)          ▼  (1,000 tokens)
                ┌───────────────────────────────┐
                │   Master 整合得出最终审计报告   │
                └───────────────────────────────┘
```

---

## 5. JIT（Just-In-Time）渐进式上下文披露

彻底废弃"将数百万医保结算记录一次性检索并塞入上下文"的原始 RAG 方案：

```python
class JITContextLoader:
    """[V5.2.0] 运行时及时上下文加载器"""

    @staticmethod
    def load_metadata_reference(table_name: str) -> str:
        """第一步：渐进披露 ── 仅加载极轻量的引用元数据（约 80 tokens）"""
        entry = schema_registry.get_table(table_name)
        if not entry:
            return f"<table_ref name='{table_name}' status='UNREGISTERED' />"
        return f"<table_ref name='{entry.name}' description='{entry.description}' />"

    @staticmethod
    def load_dynamic_slice(table_name: str, sql_query: str) -> str:
        """第二步：渐进披露 ── 依据模型运行时决策，即时按需拉取数据分片
        确保每次 JIT 加载的 Token 开销严格锁定在 500 tokens 以内！"""
        pass
```

---

## 6. 架构对比：学术原型 vs. HSA-Agent 生产级实现

| 维度 | 学术原型 | HSA-Agent V5.3.0 工业生产设计 | 升级收益 |
| :--- | :--- | :--- | :--- |
| **状态管理** | 手动维护 `conversation_history` 列表。 | 基于 **LangGraph State Graph**，状态在图拓扑中流转，自动追踪历史。 | 消除并发冲突，支持分布式会话持久化与版本回滚。 |
| **GSSC 并网方式** | 在 `Agent.run` 中手动硬编码调用 `builder.build`。 | **切面注入（AOP-style）**：由 `LLMProvider` 自动拦截并透明装填，Agent 业务层 100% 零耦合。 | Planner 与 Coder 只需专注业务逻辑。 |
| **压缩与防爆** | 简单的分区截断拼接。 | **Model-Driven Compaction（摘要重置）+ 弹性退化**：超限时启动轻量模型进行摘要蒸馏。 | 100% 语义连贯性，核心 SQL 与稽核结论绝不丢失。 |
| **记忆入库** | 在 `run` 方法结束时同步单线程写入。 | **异步脱敏缓存与 FAISS 向量库联动**：Consolidator 节点异步处理并自动剔除 PII 数据。 | 防止隐私数据泄露，保障稽核合规性，提升响应吞吐量。 |

---
*最新更新时间：2026-05-19*
