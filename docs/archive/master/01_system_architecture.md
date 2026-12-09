# HSA-Agent 系统整体架构与全链路请求生命周期

> **版本**：V3.0 (Enterprise Release)  
> **核心理念**：通过分层记忆消除幻觉，通过白盒循证确立权威。  
> **摘要**：本文档详细披露了 HSA-Agent 从用户输入到最终审计报告输出的全链路流转过程，涵盖底层数据访问机制、多智能体状态机、AST 安全防御、认知记忆网络以及联邦计算层。

---

## 1. 系统全景架构图

HSA-Agent 不是一个单一的 LLM 封装，而是一个由"分层记忆中枢"驱动的多智能体分布式代理系统。其核心由 **LangGraph** 构建的有向无环图状态机（State Machine）进行任务编排。

```mermaid
graph TD
    User((审计人员)) --> Portal[企业级指挥门户 /html]
    Portal --> AgentGraph[Agent Graph 编排层]

    subgraph "分层记忆中枢 (MemoryHub V3)"
        L1[Working Memory: 实时上下文 - Redis]
        L2[Episodic Memory: 历史审计案例 - SQLite/FAISS]
        L3[Semantic Memory: 物理Schema/行业知识 - Neo4j+FAISS]
    end

    AgentGraph --> L1
    AgentGraph --> L2
    AgentGraph --> L3

    subgraph "多智能体节点"
        Planner[Planner: 逻辑白盒化规划]
        Coder[Coder: SQL 链式执行]
        Critic[Critic: 语义一致性反思]
        Reporter[Reporter: 循证报告渲染]
    end

    AgentGraph --> Planner
    AgentGraph --> Coder
    AgentGraph --> Critic
    AgentGraph --> Reporter

    subgraph "物理基础设施"
        CK[(ClickHouse: 医保结算库)]
        RD[(Redis: 经验缓存)]
        NJ[(Neo4j: 字段图谱)]
    end

    Coder --> CK
    Planner --> NJ
```

---

## 2. 核心状态机设计

### 2.1 节点拓扑图

```text
[PLANNER] --> [SQLEXEC] (Coder) <----> [CRITIC] (Reflection/Self-Heal)
                  |
                  |-- (High Risk / 多轮失败) --> [HUMAN_APPROVAL] (HITL)
                  |
             (Success)
                  |
                  v
           [CONSOLIDATOR] --> [REPORTER] --> END
```

### 2.2 统一状态上下文 `AuditState`

```python
class AuditState(TypedDict):
    # 输入与意图
    query: str                        # 原始用户提问
    rewritten_question: str           # LLM 意图重写后的标准术语问题

    # 漏斗对齐参数 (由 ALIGNER 写入)
    aligned_codes: List[str]          # 向量 RAG 对齐的 ICD-10 前缀
    hospital_levels: List[str]        # 目标机构等级列表
    temp_table: Optional[str]         # 联邦侧载至 ClickHouse 的临时表名

    # 执行轨迹 (由 SQLEXEC 维护)
    tasks: List[str]                  # Planner 拆解的子任务
    sql_query: str                    # 当前执行的物理 SQL
    sql_history: List[str]            # 完整的 SQL 演进证据链
    raw_data: str                     # 数据库返回的物理事实样本
    execution_errors: List[str]       # ClickHouse 执行过程中的报错

    # 门控与质量
    structured_report: AuditReport    # 最终的结构化渲染报告
    error_log: str                    # 异常追溯日志
    retry_count: int                  # 错误自愈的重试计数器（上限 3 次）
    is_awaiting_human: bool           # 触发人机协作门控
    execution_trace: List[str]        # 结构化执行轨迹链路

    # 元信息
    metadata: Dict[str, Any]          # 租户 ID、路由信息、耗时追踪
```

### 2.3 五大子智能体职责矩阵

| 智能体 | 物理文件 | 核心职责 |
| :--- | :--- | :--- |
| **Planner** | `app/planner_agent.py` | 意图强化与审计子任务拆解；调用 Neo4j 拓宽模糊指令；检索避坑指南与情景记忆；通过 `FastRouter` 进行规则分流与模型定级。 |
| **Coder** | `app/coder_agent.py` | 数据库交互最前线；根据规划编写 SQL/Cypher；由 `schema_injector` 动态拉取表 DDL；通过 SQLGuardian 安全校验；`asyncio.gather` 并行执行工具。 |
| **Reflection** | `app/reflection_agent.py` | 自愈诊断专家；当 Quality Gate 拦截到报错、语义偏离、空数据时接管流转，诊断 Error 并反馈给 Coder 重试。 |
| **Consolidator** | `app/consolidator_agent.py` | 经验结晶与进化引擎；审计成功后提取成功 SQL 范式写入 Episodic 记忆；将报错记录抽象为 Avoidance 避坑指南，实现"越审越聪明"。 |
| **Reporter** | `app/report_renderer.py` | 审计报告渲染；撰写符合国家医保审计规范的《核查结论》；通过 `booster` 语义事实对齐校验，严防大模型幻觉。 |

---

## 3. 全链路请求生命周期（以实际案例说明）

以用户提问 **"感冒在小诊所花了大价钱"** 为例，完整展示七大执行阶段：

```mermaid
sequenceDiagram
    autonumber
    actor User as 👤 审计人员
    participant Planner as 🧠 PLANNER
    participant Aligner as 🔮 ALIGNER (语义漏斗)
    participant Coder as 💻 SQLEXEC
    participant DB as 💾 ClickHouse & Neo4j
    participant Critic as 🛡️ CRITIC
    participant Reporter as 📊 REPORTER

    User->>Planner: 自然语言提问
    Note over Planner: 初始化 AuditState，GSSC 注入 JIT 元数据
    Planner->>Aligner: 调度语义漏斗对齐
    Aligner->>DB: 向量 RAG 对齐 ICD-10 编码
    Aligner->>DB: 图谱多跳 Cypher 提取基层机构别名
    DB-->>Aligner: 返回 ICD 范围与侧载临时表名
    Aligner-->>Planner: 回填对齐数据至 State
    Planner->>Coder: 委派 SQL 编写（GSSC 强卡口提示词）
    Coder->>Coder: SQLGuardian AST 静态安全分析
    Coder->>DB: Phase 1：分位数基线探测
    DB-->>Coder: 返回动态统计基线（如 P95 = ¥115）
    Coder->>DB: Phase 2：基线回填，精准穿透取证
    DB-->>Coder: 提取违规证据链
    Coder->>Critic: 提交证据链与 SQL 轨迹
    Critic->>Critic: 三维反思（真实性/召回率/解释性）
    Critic-->>Coder: 不合格则退回重试
    Critic->>Reporter: 审判通过，委派报告渲染
    Reporter->>User: 输出国家飞检级 Markdown 审计报告
```

### Phase 0：提问摄入与 JIT 上下文初始化
- `ContextBuilder` 启动，扫描 ClickHouse Schema 缓存。
- **JIT 即时披露策略**：为防止模型注意力被 80+ 冗余字段"拉薄"，此时仅注入极简引用元数据（约 80 tokens），将全量字典隔离在外部，按需动态加载。

### Phase 1：认知规划与子任务拆解（PLANNER）
- 将问题拆解为明确的方法论与任务步骤（Tasks）：
  - Task 1：对齐基层定点医疗机构范围。
  - Task 2：对齐感冒类低风险病种的 ICD-10 物理前缀。
  - Task 3：动态探测单次门诊结算的分位数大盘基线。
  - Task 4：执行数据穿透，输出异常明细。

### Phase 2：语义前置拦截与联邦侧载（ALIGNER）
1. **意图重写**：将 *"小诊所"* 扩展为机构类型列表；将 *"感冒发烧"* 映射为标准医学概念；将 *"大价钱"* 转换为统计策略 `DYNAMIC_QUANTILE_95`。
2. **向量化 RAG 对齐**：提取关键词与 ICD-10 向量字典计算余弦相似度，命中对应疾病编码（如 `J00-J11`）；若相似度低于阈值则触发 LLM 零样本推理降级兜底，保证 100% 泛化。
3. **图谱多跳联邦侧载**：执行 Cypher 查询 `MATCH (h:Hospital)-[:BELONGS_TO*1..2]->(level {name: '基层医疗机构'})`，检索所有符合标准的定点机构代码，并动态写入 ClickHouse `Memory` 临时表 `fqz_temp_sl_xxxx`，作为后置 SQL `INNER JOIN` 的强对齐轨道。

### Phase 3：白盒 SQL 安全编写与双阶段执行（SQLEXEC）
1. **GSSC 钢轨卡口注入**：将对齐白盒报告以最高优先级 `<semantic_alignment_context>` XML 标签注入 CoderAgent 上下文底部，强制引用侧载表与 ICD 代码。
2. **SQLGuardian 静态审计**：通过 `sqlglot` 解析 AST，执行 DML 拦截、字段幻觉对撞、算力审计（强制索引/时间分区）。
3. **第一阶段——基线探测**：
   ```sql
   SELECT quantile(0.95)(medfee_sumamt) AS baseline
   FROM fqz_gz_jzsj_all_ql AS main
   INNER JOIN fqz_temp_sl_xxxx AS temp ON main.fixmedins_code = temp.id
   WHERE dise_code >= 'J00' AND dise_code <= 'J11'
   ```
4. **第二阶段——精准穿透**：将 P95 数值动态回填，生成最终违规证据 SQL。

### Phase 4：多智能体反思审查与上下文压缩（CRITIC）
- 三维反思审判：**真实性**（忠实于物理返回记录）、**召回率**（是否少查漏查）、**解释性**（白盒对齐过程是否完整展示）。
- 任意维度不合格则退回 SQLEXEC 自动修正后重试。
- **长时程工作记忆压缩（Compaction）**：当上下文 Token 消耗逼近 80% 时，将所有中间排错的 SQL 冗余清空，凝缩成"高保真备忘录"重启干净窗口。

### Phase 5：人机协作双轨终审（HUMAN_APPROVAL）
- 涉及大额划拨、数据导出或高危判定时，状态机在此抛出中断，强行等待人类审计专家批准后方可继续。

### Phase 6：专业级审计报告物理渲染（REPORTER）
- 按国家医保局飞检标准格式渲染报告，白盒公开 ICD-10 对齐范围、侧载临时表名、双阶段 SQL 物理证据，确保 100% 可审计性与证据链闭环。

---

## 4. 工业级审计协议

### 4.1 意图强化（Intent Enrichment）
所有行业术语（如"异地就医"、"分解住院"）必须通过 `KnowledgeGraph.expand` 映射为具体的表名、字段及枚举值范围，消除语义断层。

### 4.2 方法论白盒化（Structural Methodology）
审计报告必须包含 `核查口径` 章节，强制披露：涉及的 ICD-10 诊断编码范围、涉及的医保目录费用分类、判定异常的物理阈值（如金额 > 5000、间隔 < 24h）。

### 4.3 防御性推理（Defensive Reasoning）
当 SQL 返回结果为 0 时，禁止直接输出"未发现异常"。Agent 必须输出**负向证明**，解释其为了寻找违规所做的所有尝试（扫描的表、应用的过滤条件、覆盖的时间跨度）。

---

## 5. 演进路线

| 阶段 | 状态 | 目标 |
| :--- | :--- | :--- |
| **Phase 1: 基础设施固化** | ✅ 完成 | 重构 `app/core/memory/`；落地 `sql_history` 链式存储。 |
| **Phase 2: 经验自进化** | 🔄 进行中 | 实现 `ConsolidatorAgent` 案例自动沉淀；接入 `EpisodicMemory` 检索增强。 |
| **Phase 3: 极致透明度** | 📋 规划中 | 门户首页展示全量审计链路实时监控与 Token 成本分析。 |

> [!IMPORTANT]
> **开发铁律**：代码变动必须先修改本方案或对应的 doc 分册。禁止在未更新架构设计的情况下直接修改核心状态机（Agent Graph）。

---
*最新更新时间：2026-05-19*
