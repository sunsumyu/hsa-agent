# Argus-Agent 医保智能审计系统：设计、功能架构与面试技术全书

> **文档定位与使用指引**：  
> 本文档是 **Argus-Agent（省级医疗保险基金智能审计多 Agent 系统）** 的完整技术设计、功能架构、领域模型、工程落地与高频面试推演全景记录。  
> **供其他 AI Agent / 工程师快速建立系统级认知**：涵盖业务背景、多智能体状态机拓扑、神经符号门禁、混合检索与 SQL 编译器、长链多轮治理、真实代码反模式案例、算法原理及岗位对齐映射。  
> 🔗 返回全域文档总索引：[docs/README.md](file:///f:/chain/argus-agent/docs/README.md)

---

## 目录
1. [项目全景与核心架构哲学](#1-项目全景与核心架构哲学)
2. [多 Agent 协同编排与状态机架构 (大脑层)](#2-多-agent-协同编排与状态机架构-大脑层)
3. [混合检索与工具执行链路 (感知与行动层)](#3-混合检索与工具执行链路-感知与行动层)
4. [结构化输出与自愈容错机制 (稳定性与兜底层)](#4-结构化输出与自愈容错机制-稳定性与兜底层)
5. [高频核心追问 30 题全解析 (3 个模块各 10 题)](#5-高频核心追问-30-题全解析)
6. [核心领域模型与真实代码反模式案例](#6-核心领域模型与真实代码反模式案例)
7. [算法原理与底层数据库机制透视](#7-算法原理与底层数据库机制透视)
8. [多轮对话治理与长链记忆解耦](#8-多轮对话治理与长链记忆解耦)
9. [技能体系 (Skill) 与模型上下文协议 (MCP) 架构对齐](#9-技能体系-skill-与模型上下文协议-mcp-架构对齐)
10. [项目核心源码拓扑与代码映射清单](#10-项目核心源码拓扑与代码映射清单)

---

## 1. 项目全景与核心架构哲学

### 1.1 业务背景与使命
- **业务领域**：省级医疗保障基金合规审计与欺诈骗保稽核。
- **数据规模**：底层为 PB 级、数十亿条行记录的异构数据仓库（ClickHouse 列式分析引擎 + PostgreSQL 业务库 + Milvus / Qdrant / FAISS 向量检索 + Neo4j 欺诈图谱）。
- **痛点目标**：传统人工抽检覆盖率不足 0.1%，规则引擎硬编码无法应对隐蔽拆单、时序重叠和多机构协同套现。系统目标是通过 AI Agent 实现对海量就诊结算流水的**自动化、高确定性、可解释、证据链闭环**的智能违规排查。

### 1.2 四大底层工程哲学

```
┌────────────────────────────────────────────────────────────────────────┐
│                        Argus-Agent 四大架构支柱                        │
├────────────────────┬────────────────────┬──────────────────────────────┤
│ 1. 认知解耦         │ 2. 神经符号门禁     │ 3. 确定性 SOP + 局部路由     │
│ (Plan-and-Solve)   │ (Neuro-Symbolic)   │ (Strict State Machine)       │
├────────────────────┼────────────────────┼──────────────────────────────┤
│ 4. 深模块与窄接口   │ 5. 客观度量对账     │ 6. Token 经济学与双轨路由    │
│ (Deep Modules)     │ (Fact Grounding)   │ (Fast / Heavy Path)          │
└────────────────────┴────────────────────┴──────────────────────────────┘
```

1. **认知解耦（Cognitive Decoupling / Plan-and-Solve）**：
   - 将“**业务逻辑推导**（System 2 慢思考：谁是主体？何为违规？）”与“**代码/SQL生成**（System 1 快行动：表名、字段、函数方言）”彻底剥离。
   - 严禁让大模型在同一个 Prompt 里既看政策又查表结构还顺便写出几十行复杂 SQL，杜绝认知过载引发的逻辑错乱。
2. **神经符号门禁（Neuro-Symbolic Gate）**：
   - **大模型负责概率生成（System 1），确定性符号与编译器负责 100% 硬拦截（System 2）**。
   - 严禁单纯依靠 Prompt 堆叠或“LLM-as-a-Judge”进行自我审核。引入抽象语法树（AST，基于 `sqlglot`）、类型系统（Pydantic v2）、单一事实源注册表（Schema Registry），在物理执行前形式化拦截布尔矛盾与安全违规。
3. **确定性工作流为主，局部动态路由为辅**：
   - 弃用不可控的纯自主循环（如 ReAct），推行严格的状态图流水线（SOP）。
   - 仅在已知规则分流（FastRoute）和反思校验（Critic 纠偏/挂起）开放局部动态分支。
4. **深模块设计哲学（Matt Pocock Deep Modules）**：
   - 窄接口封装极高内部复杂度，杜绝霰弹式修改（Shotgun Surgery）。所有审计原型收敛于 `ArchetypeRegistry`，SQL 校验收敛于 `SQLGuardian`，多轮状态治理收敛于 `state_governance`。
5. **客观度量与报告对账（Fact Grounding）**：
   - 剥夺大模型在生成报告时的主观算数权。总涉案金额、总涉及人数由底层纯 Python 代码直接聚合物理查询返回的原始行，生成的真值作为硬占位符回填。
6. **Token 经济学与双轨自适应（Fast/Heavy-Path）**：
   - 80% 高频已知规则（如性别生理冲突）通过正则/关键词直接映射到编译好的算子，毫秒级短路、跳过 LLM；20% 长尾复杂任务才唤醒旗舰大模型。

---

## 2. 多 Agent 协同编排与状态机架构 (大脑层)

### 2.1 状态图拓扑流转
基于 **LangGraph** 构建的有向状态图，具备条件回环、断点持久化与人机协同挂起能力：

```mermaid
flowchart TD
    START([用户提问 / 审计任务]) --> ALIGNER[Aligner: 白盒意图对齐与指代消解]
    ALIGNER -- 闲聊/底稿直通 --> REPORTER
    ALIGNER -- L2 复杂协同 --> HUB[MULTI_AGENT_HUB: 图谱+并发SQL+盲审]
    ALIGNER -- 常规 L0/L1 --> PLANNER[Planner: 业务逻辑规划与主体锁定]
    
    HUB --> CONSOLIDATOR
    PLANNER -- Gate 1 校验通过 --> SQLEXEC[SQLEXEC: Coder 代码编写与工具执行]
    PLANNER -- Gate 1 拦截 / 意图偏差 --> CRITIC
    
    SQLEXEC -- 规则直通或执行完成 --> CONSOLIDATOR[Consolidator: 优质经验防投毒沉淀]
    SQLEXEC -- Gate 2/3 或执行异常 --> CRITIC[Critic: 反思与独立审判 Evaluator]
    SQLEXEC -- 触发高危门禁 / 置信度低 --> HUMAN[HUMAN_APPROVAL: 异步挂起任务池]
    
    CRITIC -- 逻辑缺陷 / 伪合规0行 --> PLANNER
    CRITIC -- 语法小错 / 方言自愈 --> SQLEXEC
    CRITIC -- 熔断上限到达 --> CONSOLIDATOR
    
    CONSOLIDATOR --> REPORTER[Reporter: 客观度量对账与结构化底稿渲染]
    REPORTER --> END_NODE([END: 输出审计报告])
    HUMAN --> END_NODE
```

### 2.2 节点职责划分
- **ALIGNER（对齐节点）**：处理长链多轮对话。负责指代消解、上下文继承判断（是追问、打回重查还是全新任务），并在新一轮开始时应用无副作用清洗补丁（Turn Reset Patch）。
- **PLANNER（规划节点）**：纯领域分析。输出解耦后的结构化意图（`AuditSubject`、`ViolationFeature`、`AuditArchetype`），明确定性与定量门槛，**严禁编写具体 SQL 代码**。
- **SQLEXEC / CoderAgent（执行节点）**：接收 Planner 的目标，结合经过剪枝的 Schema Hint 与动态 Few-shot，合成 ClickHouse SQL，通过安全沙箱调用工具执行查询。
- **CRITIC / ReflectionAgent（反思节点）**：拥有独立审判视角（Evaluator-Optimizer）。拿着最初的业务意图核验执行结果，区分“真合规”与“伪合规”，提供带归因的诊断反馈（Diagnostic Feedback）。
- **CONSOLIDATOR（固化节点）**：经验沉淀网关。提取成功的问答对作为动态 Few-shot 样本，入库前经防投毒门禁拦截脏数据。
- **REPORTER（报告节点）**：客观底稿汇编。调用纯代码统计器提取物理行总额，结合结构化模板渲染合规审计报告。
- **HUMAN_APPROVAL（人机协作挂起节点）**：持久化当前快照，释放线程，注册至分布式任务池，等待外部专家 Webhook 回调唤醒。

### 2.3 强类型状态契约（`AuditState` 三层架构）
按“核心通用状态 + 业务领域上下文”解耦分层：Layer 1 / Layer 2 定义在 `app/core/state.py`，Layer 3 医保领域上下文与最终组合 `AuditState`（别名 `HSAAuditState`）定义在 `domains/hsa/state/case_state.py`：

```python
# app/core/state.py
class WorkflowState(TypedDict, total=False):
    """Layer 1: 框架通用运行时状态"""
    messages: Annotated[Sequence[BaseMessage], _default_message_reducer] # 带滑窗净化的 Reducer
    session_id: str
    retry_count: int               # 刚性限制：MAX_RETRIES = 1
    plan_retry_count: int
    sql_retry_count: int
    tool_step_count: int
    error_log: Optional[str]       # 携带客观诊断，驱动条件路由
    human_input: Optional[str]
    is_awaiting_human: bool        # 挂起标识
    loop_count: int
    next_step: str

class TaskArtifacts(TypedDict, total=False):
    """Layer 2: 数据任务通用中间态"""
    tasks: List[str]               # 解耦后的子任务列表
    sql_query: str                 # 当前生成的 SQL
    sql_history: Annotated[List[str], _overwrite_list] # 历史执行轨迹
    raw_data: str                  # 数据库返回的原始数据
    evidence_row_count: int        # 证据通道实际可解析行数
    sql_validated: bool
    execution_trace: List[str]
    schema_hint: Optional[str]
    metadata: Annotated[Dict[str, Any], _merge_dict]
    retrieved_citations: Annotated[List[Dict[str, Any]], _merge_citations]

# domains/hsa/state/case_state.py
class AuditDomainContext(TypedDict, total=False):
    """Layer 3: 医保审计专属业务上下文"""
    audit_findings: List[AuditFinding]          # 违规事实证据列表
    structured_report: Optional[AuditReport]    # 结构化终审报告
    audit_feedback: Optional[AuditFeedback]    # Critic 判定反馈
    methodology: str                            # 规划的方法论
    business_scope: Optional[str]
    temp_table: Optional[str]                   # 中间临时表
    current_turn_query: Optional[str]
    accumulated_findings: Annotated[List[Dict[str, Any]], _overwrite_list]
    turn_type: Optional[str]
    audit_notes: Annotated[List[str], _overwrite_list]

class AuditState(WorkflowState, TaskArtifacts, AuditDomainContext):
    """组合成的全局状态容器（HSAAuditState = AuditState）"""
```

---

## 3. 混合检索与工具执行链路 (感知与行动层)

```
用户提问 (limit=5, candidate_pool_multiplier=3)
   │
   ├─► 原问题   (1 条查询) ──► recall(limit=15) ── 底层实际取 10 条 ─┐
   ├─► MQE 扩展 (3 条查询) ──► 依次 recall(limit=15) ─ 3 × 10 = 30 条 ┼─► 汇总池 all_hits (去重前最多 50 条)
   └─► HyDE 段落 (1 段文本) ──► recall(limit=15) ── 底层实际取 10 条 ─┘             │
                                                                                   ▼
                                                            BM25 稀疏重排序 (不额外查库，产出第 6 路榜单)
                                                                                   │
                                                   ┌───────────────────────────────┘
                                                   ▼
                            RRF 倒数秩融合 (5 路 Dense + 1 路 BM25, k=60)
                                    截取 max(limit×2, 20) = Top-20
                                                   ▼
                        以「原始 query」调 bge-reranker-v2-m3 精排 (0.5s 超时降级回 RRF)
                                      最终保留 limit = Top-5
```

### 3.1 层次化切片与 RRF 融合
- **切片策略（Chunking）**：由 `app/core/memory/markdown_chunker.py`（`split_paragraphs_with_headings` / `chunk_paragraphs`）按 Markdown 标题层级维护 `heading_path` 面包屑（法规语料在 `scripts/chunk_and_ingest_corpus.py` 按 `## / ### / ####` 拼入 `【part > chapter > title】`）；PDF/结构化文档由 `app/core/documents/`（`pdf_structure_extractor.py` + `document_store.py`）抽取 `DocumentTable` 整体作为标准 Markdown 表格按表号读取；通用语义分块按 CJK 加权（汉字 1.5 / 英文 0.4）以 `chunk_tokens=500`、`overlap_tokens=50`（**10% 重叠窗口**）切分。
- **各路召回数量明细（默认 `limit=5`、`candidate_pool_multiplier=3`）**：

| 阶段 / 通道 | 查询数 | 单路传参 / 实际召回 | 合计最多 | 源码位置 |
| :--- | :---: | :--- | :---: | :--- |
| **原问题 Dense** | 1 条 | 传参 `15`，底层固定查 `10` 条 | **10 条** | `tool.py:99-108`、`semantic.py:147` |
| **MQE 多查询扩展 Dense** | **3 条**（`n=3`） | 每条传参 `15`，底层各查 `10` 条 | **30 条** | `rag_utils.py:21-40`、`tool.py:87-89` |
| **HyDE 假设段落 Dense** | **1 段** | 传参 `15`，底层固定查 `10` 条 | **10 条** | `rag_utils.py:46-65`、`tool.py:90-92` |
| **BM25 全量独立稀疏召回** | 1 条（原始 `query`） | 与 Dense 并发检索 `VectorStorage.items` 全量租户语料（`score > 0`），无命中/失败时回退重排 `all_hits` | 最多 **15 条**（独立第 6 路榜单） | `tool.py`、`semantic.py:search_bm25`、`vector.py:search_bm25`、`rag_fusion_ranker.py:bm25_search_corpus` |
| **RRF 融合截断**（`k=60`） | 5 路 Dense + 1 路 BM25 | 截取 `max(limit * 2, 20)` | **Top-20** | `tool.py:115-120`、`rag_fusion_ranker.py:99-135` |
| **线上 Rerank 精排** | 原始 `query` | `bge-reranker-v2-m3`（`0.5s` 超时降级回 RRF） | **Top-5** | `tool.py:123-127`、`rag_fusion_ranker.py:204-240` |

- **关键演进（为何不能只用候选池内 BM25 重排）**：早期 `RAGTool` 的 BM25 仅对 Dense 已捞回的 `all_hits`（最多 50 条）做内存二次重排，只能给池内专名提权，**无法突破 Dense 召回上限**（冷门编码若未进前 50 名便永远漏召回）。现已在 `VectorStorage.search_bm25` / `SemanticMemory.search_bm25` 中补齐**独立全量语料 BM25 召回通道**（按租户隔离、仅返回 `score > 0` 命中项），与 5 路 Dense 并发查库后作为第 6 路独立榜单参与 `RRF (k=60)` 融合；底层 `milvus_vector_adapter.py` 则进一步提供服务端原生 `dense + sparse` 双索引物理混合检索。
- **RRF 融合算法**：不采用极值敏感的线性加权打分，采用倒数秩融合公式：

$$
\text{RRF\_Score} = \sum_{m \in \{\text{Dense}, \text{BM25}\}} \frac{1}{k + \text{rank}_m(d)} \quad (k=60)
$$

### 3.2 动态 Few-Shot 与防投毒门禁（Anti-Poisoning Gate）
- 样本向量化时，将“问题描述 + 审计原型标签 + 目标物理表名”拼接向量化，保证召回的示范不仅字面相似，而且 SQL 拓扑同构（如均包含跨行子查询）。
- 任何试图存入经验库的 SQL，必须先经过 AST 静态矛盾检查器。凡包含恒假逻辑、标量互斥或非法区间的代码直接拒绝入库，切断脏经验自我强化的恶性循环。

### 3.3 数据库 Schema 动态裁剪（Schema Linking）
- **表级裁剪（Table Linking）**：`SceneTableSelector` 根据分类器只暴露 1 张推荐主表 + 最多 2 张候选关联表，数十张无关表被物理屏蔽。
- **列级裁剪（Column Pruning）**：通过 `FieldKnowledgeGraph` 仅提取相关字段及其业务注释，剔除冗余字段。
- **补救机制**：若执行报错 `Unknown identifier` 或 AST 发现缺少 JOIN 键，`TableRelationLinker` 触发拓扑补齐，在下一轮重试中按需动态挂载关联表。

### 3.4 SQL 安全哨兵与语法预检（`SQLGuardian`）
- **AST 节点类型检查**：使用 `sqlglot` 将 SQL 解析为抽象语法树，遍历所有语法节点，严禁出现 `DROP`, `DELETE`, `UPDATE`, `ALTER`, `TRUNCATE`, `INSERT` 等非只读节点。
- **形式化逻辑矛盾拦截**：拦截二元枚举全排除、区间倒置、标量冲突等 9 类恒假矛盾。
- **复杂度与成本限制**：强制校验大表是否包含索引键（`psn_no`/`setl_id`）或时间过滤字段（`setl_time`/`start_date`/`end_date`），否则直接抛出 `SQLComplexityError` 阻断全表扫描；数据库物理配置 `readonly=1` 与 10 秒硬超时熔断。

---

## 4. 结构化输出与自愈容错机制 (稳定性与兜底层)

```
大模型生成原始文本
       │
       ▼
[Level 1: 正则剥离] 剔除 ```json 标记与首尾寒暄文本
       │
       ▼
[Level 2: json_repair] AST 容错修复多余逗号、缺失括号、未转义引号
       │
       ▼
[Level 3: Pydantic 校验] @field_validator / @model_validator 业务逻辑对账
       │
 ┌─────┴───────────────────────┐
 │ 通过                         │ 失败 (ValidationError)
 ▼                             ▼
直接放行 (0 额外 Token 消耗)   [Level 4: 增量自愈重试 (Delta Context)]
                               只截取报错字段与局部上下文，重试上限 1 次
                               │
                         ┌─────┴──────────────────────┐
                         │ 重试成功                   │ 重试仍失败
                         ▼                            ▼
                      正常交付            [Level 5: 确定性代码降级]
                                          AuditMetricEvaluator 物理数据直出报告
                                          打上 PENDING_MANUAL_REVIEW 标记
```

### 4.1 核心自愈原则
1. **代码能修的，绝不劳烦大模型**：通过正则与 `json_repair` 处理 80% 的格式毛病，不产生额外 LLM 调用。
2. **局部增量诊断重试（Delta Context Repair）**：重试时不重发全量长 Prompt，只截取 Pydantic 报错路径（如 `findings[0].amount: 必须 >= 0`）与错误 JSON 片段，上下文从 10K 压缩到 800 Tokens，防注意力发散。
3. **刚性熔断（`MAX_RETRIES = 1`）**：单轮重试仅限 1 次，杜绝多轮乒乓推诿。
4. **终极代码兜底（Fallback Mesh）**：若重试仍失败，直接调用 `AuditMetricEvaluator` 与 `RowTotalsExtractor` 对 ClickHouse 返回的物理数据做代码级求和，生成保底报告，HTTP 接口永远保证 200 结构化交付，绝不发生 500 崩溃。

---

## 5. 高频核心追问 30 题全解析

### 模块一：意图识别与多 Agent 协同编排（大脑与路由层）

#### Q1 架构权衡：为何弃用纯 ReAct 改用“SOP 确定性工作流 + 局部动态路由”？
- **面试标准回答**：医保基金审计要求严格可解释与证据链闭环，纯 ReAct 在复杂跨表场景中极易在多轮工具调用中迷失、陷入循环或产生幻觉。我们将骨干链路设计为确定性 SOP（Aligner $\to$ Planner $\to$ SQLEXEC $\to$ Critic $\to$ Consolidator $\to$ Reporter）。仅在 FastRouter（已知规则短路跳过 LLM）和 Critic（反思核验打回/挂起）开放局部动态路由。
- **深度原理解释**：审计业务必须步步留痕。SOP 保证了无论模型表现如何波动，系统的工程下限受状态机死死锁住。

#### Q2 意图识别设计：前置意图如何实现？模糊/复合意图如何处理？
- **面试标准回答**：采用分层漏斗架构：① 规则层（FastAuditRouter）毫秒级短路高频场景；② 语义层由高性价比小模型结合 `ArchetypeRegistry`（`ArchetypeCategory` 定义 11 类范畴，`audit_archetypes.yaml` 注册 10 个原型）结构化提取。模糊提问触发澄清追问（Clarification Prompts）；复合意图由 Planner 拆解为多个带独立 Task ID 的子任务调度。
- **深度原理解释**：避免无脑调用旗舰模型 Function Calling，把 80% 的确定性请求拦截在规则层，降低系统首字延迟并节约成本。

#### Q3 上下文通信协议：Context Schema 包含哪些字段？传递全量历史还是结构化状态？
- **面试标准回答**：绝不传递散乱聊天记录。基于 `AuditState` 契约分三层传递：Layer 1 框架通用态（会话ID、重试计数、滑窗清洗后的 messages）；Layer 2 任务中间态（结构化 tasks、sql_query、raw_data、execution_trace）；Layer 3 领域专属态（audit_findings、structured_report、audit_feedback）。下游节点只按需订阅所需切片字段（State Projection）。
- **深度原理解释**：隔绝历史噪音污染，降低 60% 以上的序列化传输与 Token 消耗，使每个 Agent 具备确定性的单元测试契约。

#### Q4 信息衰减问题：长链多节点流转中，如何解决对初始业务约束的遗忘？
- **面试标准回答**：采用“状态快照只读锚定（Anchor Pinning）+ Prompt 动态组装前置注入”。Planner 锁定的核心约束（原始问题、审计主体、任务原型）写入 State 不可变字段；后续所有 Agent 的 Prompt Assembler 强制将该锚点作为顶级 System 约束拼在最前，与动态执行日志做物理区隔。
- **深度原理解释**：利用大模型的首尾注意力优势（Recency Bias），对抗“迷失在中间（Lost in the Middle）”缺陷。

#### Q5 防死锁与循环控制：如何防止 Agent 互相推诿陷入死循环？
- **面试标准回答**：推行“刚性熔断（`MAX_RETRIES = 1`）+ 差异化归因反馈（Diagnostic Feedback）+ 确定性降级”。Critic 打回时必须给出具体归因指令；重试 1 次若仍失败，启动纯代码度量工具根据物理数据直出兜底底稿，并将风险标定为 `PENDING_MANUAL_REVIEW` 推送人工待办。
- **深度原理解释**：杜绝盲目重试。0 结果往往是因为数据库无违规或意图相反，重试必须带方向，且次数必须极其克制。

#### Q6 状态机并发与隔离：并行子任务如何处理状态合并（State Reducer）与冲突？
- **面试标准回答**：为 LangGraph State 属性挂载专用 Reducer：`messages` 挂载 `_default_message_reducer`（去重截断）；子任务发现列表 `audit_findings` 挂载追加式 Reducer（`_merge_list`）；决定性字段采用覆盖式 Reducer（`_overwrite_list`）；分布式环境下使用 Redis 租户级分布式锁（`RedisSafeLock`）做原子性写入隔离。
- **深度原理解释**：利用声明式 Reducer 解耦并发状态汇聚，免去在业务代码中到处手动加锁。

#### Q7 粒度拆分原则：划分 Planner、Coder、Critic、Reporter 的依据？合并的危害？
- **面试标准回答**：依据单一职责原则（SRP）与认知解耦。Planner 专攻业务逻辑（System 2），Coder 专攻 SQL 语法（System 1），Critic 充当独立审判员。若把 Coder 与 Critic 合并，会引发“同频幻觉（Self-affirmation Bias）”，模型倾向于认可自己写的代码；过细拆分则会导致端到端延迟翻倍、状态序列化开销激增。
- **深度原理解释**：生成器-判别器（Actor-Critic）拓扑在复杂推理中能显著打破模型的自圆其说。

#### Q8 框架选型：为什么用 LangGraph 而非 AutoGen 或手写脚本？遇到哪些坑？
- **面试标准回答**：AutoGen 偏向不可控群聊，难以保证合规严肃性；手写脚本难以承载复杂的异步带环、快照恢复与状态合并。LangGraph 原生支持有向图与检查点。踩坑点：原生 State 容易无限膨胀，为此自研了 `state_governance` 做分层治理与无副作用清洗补丁；此外封装了 `pipeline_tracker` 实现全节点白盒化追踪。
- **深度原理解释**：成熟框架负责调度骨架，自研中间件负责业务防腐，研发性价比最高。

#### Q9 长周期任务与断点续传：服务中断时如何实现状态持久化与恢复？
- **面试标准回答**：挂载外部 Checkpointer（开发环境 SQLite，生产环境 PostgreSQL `AsyncPostgresSaver`）。每个节点执行完毕自动对 State 做增量快照；崩溃重启后，调度器根据会话 `thread_id` 加载最新的合法 Checkpoint 原地恢复，跳过已完成的前置推理节点，保证幂等执行与零 Token 浪费。
- **深度原理解释**：大数据量分析耗时较长，Checkpoint 机制保障了分布式系统的容灾鲁棒性。

#### Q10 人工介入（Human-in-the-loop）：如何实现任务挂起与异步回调？
- **面试标准回答**：设计了非阻塞的 `HUMAN_APPROVAL` 挂起节点。触发门控时，将当前 State 注册至分布式任务池 `task_pool.submit_task(thread_id, state, reason)`，打上 `is_awaiting_human=True`，状态机立即流转至 `END` 释放线程；人工在后台审批后，通过 Webhook 调用图执行器的 `resume` 接口，携带人工批注恢复执行。
- **深度原理解释**：严禁在进程内 `time.sleep()` 阻塞等待。状态落库、进程退出、信号唤醒才是生产级做法。

---

### 模块二：混合检索与工具执行链路（感知与行动层）

#### Q11 切片策略：复杂的政策与内嵌表格如何避免语义截断？
- **面试标准回答**：采用层次化结构感知切片（`markdown_chunker.py`）。按 Markdown 标题层级维护 `heading_path` 面包屑（法规入库拼入 `【part > chapter > title】`）；内嵌表格由 `pdf_structure_extractor.py` 抽取为结构化 `DocumentTable`，通过 `document_store.get_table` / `get_document_table` 整体以 Markdown 表格读取；正文段落按 CJK 加权 Token 估算（汉字 1.5 / 英文 0.4）以 `chunk_tokens=500`、`overlap_tokens=50`（**10% 滑动重叠窗口**）切分。
- **深度原理解释**：孤立条款离开父级范围（如适用人群、前提条件）会导致判据完全颠倒，面包屑上下文是专业 RAG 的基石。

#### Q12 混合检索权重融合：Dense 与 BM25 各自优劣？如何融合？
- **面试标准回答**：Dense 善于捕捉模糊意图与语义泛化，但对专有名词、药品编码极不敏感；BM25 对精准编码和条款序号具备 100% 召回率，但无法识别同义词。我们使用 RRF（倒数秩融合）而非线性打分。RRF 仅依赖两路召回的相对排名（$k=60$），摆脱了余弦值与 TF-IDF 分值域不统一的问题，鲁棒性极高。
- **深度原理解释**：线性加权调参极其脆弱，换个 Embedding 模型或文档长短变动就会导致分值分布漂移，RRF 具有极佳的工程免维护性。

#### Q13 Rerank 的收益与代价：Top-K 漏斗如何设置？
- **面试标准回答**：精排能够有效解决 Bi-Encoder 向量空间无法捕捉深层交叉语义的问题。针对延迟与高可用，我们构建了**两阶段漏斗 + 熔断降级**：
  1. 粗排阶段：MQE/HyDE 多路 Dense 召回 + BM25 稀疏打分 $\to$ RRF (`k=60`) 融合截取候选池（`max(limit*2, 20)`）；
  2. 精排阶段：若配置了 `RERANK_API_URL`，将候选池送入线上 Cross-Encoder Rerank API（默认 `BAAI/bge-reranker-v2-m3`），并设置 `0.5s` 硬超时——**一旦未配置、超时或接口异常，自动平滑降级回 RRF 排序**（记忆检索侧则采用纯内存 4 因子 `HybridReranker`）；最终仅取 Top-3~5 核心依据注入 LLM 上下文。
- **深度原理解释**：Bi-Encoder 无法捕捉 Token 级别的交互注意力，Reranker 精排是消除 RAG 幻觉的关键一步。

#### Q14 动态 Few-shot 注入：如何检索样本？样本库如何防投毒？
- **面试标准回答**：将“用户问题 + 审计任务原型（如伴随缺失、时序重叠）+ 目标表名”组合向量化存储。检索时优先按原型标签软过滤，确保召回的示范在 SQL 拓扑结构上高度同构。设立防投毒门禁：只有通过 AST 静态矛盾检查且物理执行通过的 SQL 才能通过 Consolidator 入库。
- **深度原理解释**：教模型“语法结构与拓扑逻辑”远比教它“匹配字面关键词”有效；切断脏样本入库可防止模型学坏。

#### Q15 数据库 Schema 裁剪：上千个字段如何防上下文爆炸？漏表如何补救？
- **面试标准回答**：采用 `SceneTableSelector` + `TableRelationLinker` + `AdaptiveSelector` 三级裁剪：先按场景从数百张表中锁定 1 张主表 + 最多 2 张关联表；再通过图谱按需提取列注释与物理枚举。若执行报错提示缺少外键，Coder 捕获异常触发拓扑补齐，在下一轮中动态补入关联表。
- **深度原理解释**：全量塞入 Schema 会导致模型在大量同名字段中选错列，且大幅拉长推理时间。

#### Q16 业务黑话与枚举对齐：如何解决自然语言与数据库状态码的鸿沟？
- **面试标准回答**：实行“单一事实源枚举契约（SSOT Enum Contract）+ 字段知识图谱”。所有枚举值唯一注册在 `schema_registry.yaml` 中（如明确男性对应 `gend LIKE '1%'`，防尾部空格）。提示词严禁模型自由臆测，所有状态码由 `AdaptiveSelector` 从注册表提取，以正向规则强制注入。
- **深度原理解释**：Prompt 叮嘱“不要猜”防不住模型的幻觉，必须在工程层维护权威数据字典并在上下文中以硬性事实喂给模型。

#### Q17 SQL 语法预检与安全拦截：SQLGuardian 查什么？如何防止慢查询？
- **面试标准回答**：基于 `sqlglot` 构建抽象语法树做静态审计：① 遍历所有 AST 节点，严禁出现非只读操作（DROP、DELETE 等）；② 形式化检验 9 类布尔恒假矛盾；③ 强制校验大表索引与时间过滤条件（缺失时抛出 `SQLComplexityError` 拦截全表扫）；④ 数据库账号物理配置 `readonly=1` 及 10 秒硬超时熔断。
- **深度原理解释**：单纯依靠文本关键词过滤容易被注释和嵌套绕过，基于 AST 的解析是唯一可靠的语法防御手段。

#### Q18 自适应修正边界：SQL 语法正确但业务逻辑错（查出 0 行）怎么发现？
- **面试标准回答**：针对 0 结果设立了“零发现基线合规判定与主客体一致性核验”。Critic 介入对比意图主体与 SQL WHERE 条件，检查是否发生“主客体颠倒”或“单行伪排除”。若判定为伪合规，生成具体诊断记忆打回 Coder 重试；若确认逻辑无误且全库确实无违规，才确认为合规事实正常放行。
- **深度原理解释**：传统 Text-to-SQL 往往误将 0 条结果当成成功，但在审计中 90% 的 0 结果都是由于逻辑条件颠倒所致。

#### Q19 跨源数据联动：RAG 查政策与 Text-to-SQL 查流水是串行还是并行？
- **面试标准回答**：严格采用串行解耦拓扑。第一步先由 RAG 检索政策法规；第二步由 Planner 从政策中抽取出定量的硬性门槛（如开药天数上限 30 天）；第三步将该数值作为确定性常量注入 Coder 上下文，直接写进 SQL 的过滤子句中。
- **深度原理解释**：并行执行会导致 Coder 在不知道政策具体阈值的情况下盲猜 SQL，产生无解的逻辑混乱。

#### Q20 工具调用幻觉：如何防止模型选错工具或编造参数？
- **面试标准回答**：① 工具上下文动态作用域（Tool Scoping）：Planner 只暴露检索与元数据工具，Coder 仅剪枝保留 6 个核心执行与算子工具；② Description 中编写强烈的负向禁令（Negative Constraints）；③ 入参使用 Pydantic v2 模型（如 `ToolCallRequest` + `@field_validator`）做强类型与白名单校验。
- **深度原理解释**：根据当前状态机节点将工具候选集从数十个剪枝到个位数，将大模型的选择空间降到最小。

---

### 模块三：结构化输出与自愈容错机制（稳定性与工程兜底）

#### Q21 Pydantic 校验设计：除了类型检查，如何校验深层业务逻辑？
- **面试标准回答**：两层防线配合：① 在入参/规则契约（如 `ToolCallRequest`、`rule_execution`）中使用 Pydantic `@field_validator` 做字段合法性与白名单约束；② 在最终报告生成前，通过纯 Python 确定性对账模块（`AuditMetricEvaluator` / `RowTotalsExtractor`）直接从底层查询结果剥离 `UNION ALL` 汇总行并精确核算 `total_amount` 与违规条数，前置注入报告模板，杜绝算术幻觉。
- **深度原理解释**：类型检查管不了“业务胡编乱造”。跨字段数值自洽校验是杜绝 AI 报告出现小学生算术级破绽的核心屏障。

#### Q22 为什么需要外层 Pydantic 拦截器，而不能只依赖原生 Structured Outputs（受限解码 FSM）？
- **面试标准回答**：原生的受限解码解决的是**语法合规（Syntax Valid）**，它只能保证字段是 float，但无法保证金额大于 0、无法做跨字段平衡校验、更无法保证引用的政策真实存在（**无法保证 Semantic Truth**）。外层拦截器负责兜底深层业务规则，并驱动携带诊断记忆的增量自愈。
- **深度原理解释**：“格式正确”不等于“结果正确”，将格式解析与业务真理门禁等同起来是系统设计的大忌。

#### Q23 自愈重试 Prompt 组装：捕获 ValidationError 后如何避免 Token 翻倍？
- **面试标准回答**：采用局部增量诊断重试（Delta Context Repair）。捕获 Pydantic 的 `ValidationError.errors()`，只提取错误的字段定位（`loc`）和错误原因（`msg`）；仅携带：任务简要摘要 + 上轮错误 JSON 片段 + 精准报错信息，上下文从 10K 压缩至 800 Tokens 以内，修复成功率达 95% 以上。
- **深度原理解释**：长 Prompt 全量重发不仅成本高，而且会引入大量上下文噪音，导致模型顾此失彼修出新错误。

#### Q24 格式预清洗：进入 Pydantic 校验前是否有纯代码容错？能修的代码还会重试吗？
- **面试标准回答**：推行“代码能修的，绝不劳烦大模型”铁律。第一级正则剥除 Markdown 代码块标记（````json ... ````）及多余寒暄文字；第二级通过 `json_repair` 自动补齐缺失括号、去除尾部多余逗号、修复未转义双引号。只要代码修复后通过 Pydantic 校验，**直接放行，完全不消耗 LLM 重试**。
- **深度原理解释**：为一个小小的逗号重新调一次大模型是极度不合格的工程实现，纯代码清洗将响应耗时从秒级拉回毫秒级。

#### Q25 重试退避与彻底失败兜底：连续失败后系统如何保证流水线不崩溃？
- **面试标准回答**：自愈上限严格锁定为 1 次（`MAX_RETRIES = 1`）。连续失败后启动三级降级兜底网：直接调用底层纯 Python 的 `AuditMetricEvaluator` 与 `RowTotalsExtractor` 对数据库物理执行结果进行代码统计，将基础数值填入保底报告模板，打上 `PENDING_MANUAL_REVIEW` 标签，确保 HTTP API 永远返回合规结构体。
- **深度原理解释**：企业级应用绝不能因 LLM 格式故障抛出 500 异常导致前端白屏。即使 AI 瘫痪，基础数据统计依然具备业务价值。

#### Q26 多模型动态路由策略：大小模型如何协同？小模型翻车如何升级？
- **面试标准回答**：实行“静态能力基线绑定 + 运行时故障无缝升配（Escalation Fallback）”。轻量高频节点（意图分类、清洗、抽取）绑定 **LIGHT 模型（如 Gemini Flash / 8B 模型）**，兼顾低延迟与低成本；核心思考节点绑定 **HEAVY 旗舰模型（如 DeepSeek-V3 / GPT-4o）**。LIGHT 模型发生错误或格式解析失败时，重试逻辑自动升配至 HEAVY 模型兜底。
- **深度原理解释**：全用大模型成本过高，全用小模型智力不足。分级绑定加动态升配是降本增效的最优解。

#### Q27 异构模型 Prompt 兼容性：不同厂商模型对格式遵循度差异大，如何统一抽象？
- **面试标准回答**：构建统一适配层（Provider & Adapter Pattern）。Prompt 拆分为：与模型无关的领域规则（Core Domain Rules）+ 针对特定模型族群的方言修饰器（Dialect Decorators）。小模型自动追加强制 Few-Shot 和闭合标签；大模型使用精简 Schema；外部统一经由 Response Sanitizer 清洗，上层 Agent 完全无感。
- **深度原理解释**：消除业务代码中的 `if-else` 分支，通过适配器模式实现大模型即插即用替换。

#### Q28 延迟与吞吐量优化：长耗时 JSON 生成如何降低用户感知延迟？
- **面试标准回答**：① SSE 双轨流式渲染：将模型的思考链路（Thinking Process）和状态切换（如正在生成 SQL、正在查询 ClickHouse）实时推送到前端，**首字感知延迟（TTFT）压至 300ms 以内**；② 基于 Redis 建立 SQL 签名与意图缓存（Action Cache），高频查询 **20ms 直出**；③ 最终长报告采用流式增量解析预检。
- **深度原理解释**：消除用户面对白屏等待 20 秒的焦虑感，通过即时事件通知大幅提升用户体验。

#### Q29 解析成功率真实统计口径：一次成功率是多少？重试救回多少？
- **面试标准回答**：在自动化回归集中的真实口径：**一次解析成功率（First-pass）在 92% ~ 94%**；通过 `json_repair` 与正则代码清洗直接提升至 **97.8%**；剩余 2.2% 触发携带诊断的单次重试，救回约 1.7%，最终综合有效解析率达到 **99.5%**；剩余 0.5% 坏 Case 主要为超长输出触发 Token 物理截断（断头 JSON）或极端矛盾输入，走代码兜底。
- **深度原理解释**：分层展示指标是具备深厚实战经验最有力的证明，切忌张口就说“模型一次性成功率 99.5%”。

#### Q30 防止纠偏引发新幻觉：大模型为了合规而胡编乱造字段怎么办？
- **面试标准回答**：① 显式允许可空（Explicit Nullability）：非绝对必要字段在 Schema 中声明为 `Optional[T] = None`；② 提供合法的显式未知枚举：在原因与依据中提供 `'UNCONFIRMED'` 或 `'DATA_ABSENT'` 选项；③ 增加置信度评分（`confidence_score`）：要求模型填报时同步打分，置信度过低直接剥离转人工。
- **深度原理解释**：每个字段都强制必填，大模型在找不到信息时为了通过校验只能硬编，留出合法的“我不知道”是抑制幻觉的关键。

---

## 6. 核心领域模型与真实代码反模式案例

### 6.1 医保审计核心业务原型（`AuditArchetype`）
定义在 `domains/hsa/planning/audit_intent_planner.py`（10 个枚举项，含 `SPLIT_BILLING`、`DRUG_RESALE`、`GENERAL`；对应 `ArchetypeRegistry` 11 类范畴），其中最具代表性的 7 个核心原型如下：
1. **EXCLUSION_MUTEX（互斥排他型）**：主体生理属性与诊疗项目适应症冲突（如男性做宫内节育、男性开具妇科专属性中成药）。
2. **TEMPORAL_OVERLAP（时序重叠型）**：同一参保人在同一时间区间在两家异地医院并发住院。
3. **FREQUENCY_OUTLIER（频次与统计离群型）**：超量开药、单笔高额离群、远超同级医院 P95/P99 分位数。
4. **MISSING_COMPANION（伴随依赖缺失型）**：某诊疗项目的计费必须以特定前提项目为依据，但前提记录缺失（如无手术收取麻醉费）。必须就诊粒度跨行核对。
5. **REVERSAL_REFUND（负数冲正与退费型）**：核查退费、冲正明细（`det_item_fee_sumamt < 0`），注意数量 `cnt` 为负数而非聚合计数。
6. **ZERO_FINDINGS_BASELINE（零发现基线合规型）**：规则排查未发现任何异常数据，系统确认为合规事实，避免无效重试。
7. **DIRECTORY_INSPECTION（目录与字典核查型）**：定点机构等级范围、行政区划、西药目录核查，路由至字典表而非流水大宽表。

### 6.2 真实代码反模式案例 1：主客体颠倒（Subject-Object Reversal）
- **用户问题**：“排查男性参保人开具益母草颗粒和地屈孕酮片的违规结算明细。”
- **大模型错误**：被“益母草、地屈孕酮片（妇科药）”吸引，错误推导主体为女性，生成 `WHERE gend = '2'` 或 `WHERE gend NOT LIKE '1%'`，导致真正的男性违规者全部漏掉，查出全是正常女性。
- **真实代码解法（`audit_intent_planner.py`）**：
  ```python
  is_male_subject = any(kw in q for kw in ["男性", "男患者", "男参保", "男", "male"])
  has_female_item = any(kw in q for kw in cls.FEMALE_ONLY_KEYWORDS) # 益母草、地屈孕酮、节育器...

  if is_male_subject and has_female_item:
      return AuditIntent(
          audit_subject="男性参保人",
          violation_feature=matched_feature,
          archetype=AuditArchetype.EXCLUSION_MUTEX,
          target_gender="1",
          enforcement_guidance=(
              "【强约束】本场景属于性别互斥排他违规！"
              "违规主体为男性，必须正向筛选 `gend LIKE '1%'`，"
              f"违规特征为女性专属项目（如 `hilist_name LIKE '%{matched_feature}%'`）。"
              "严禁在 WHERE 子句中排除男性！"
          )
      )
  ```

### 6.3 真实代码反模式案例 2：Top-N 排名查询被强塞全表分位数基线
- **用户问题**：“查询住院总费用最高的前 10 名患者。”
- **大模型错误**：方法论中规划“先全表计算分位数 P95 基线阈值，然后筛选大于基线的记录，再排序取前 10”。对数亿行 ClickHouse 大宽表做全表分位数计算会导致严重的性能瓶颈甚至超时崩溃。
- **真实代码解法（`app/core/intent_validator.py`）**：
  ```python
  if query_type in (QueryType.RANKING, QueryType.TOP_N):
      # 若问题包含基线对比语义（如"高于平均"），允许保留基线计算
      if not needs_baseline_filter:
          forbidden_words = ["基线", "分位数", "quantile", "先计算", "计算阈值", "计算基线"]
          for word in forbidden_words:
              if word in methodology_lower:
                  passed = False
                  errors.append(
                      f"排名类/Top-N查询（{query_type.value}）方法论中包含了不必要的前置基线计算特征: '{word}'。"
                  )
  ```

### 6.4 真实代码反模式案例 3：药店小额购药硬编码 5000 元大额阈值
- **用户问题**：“核查某零售药店是否存在异常购药违规行为。”
- **大模型错误**：套用大病住院经验，在方法论里规划“阈值设置为大于 5000 元”。实际药店单笔通常几十到几百元，5000 元门槛导致返回 0 行，造成严重漏网（Recall=0）。
- **真实代码解法（`intent_validator.py`）**：
  ```python
  elif query_type == QueryType.THRESHOLD_FILTER:
      is_pharmacy = "药店" in original_query or "购药" in original_query
      if is_pharmacy:
          hard_limits = re.findall(r'(?:大于|超过|固定阈值|阈值设置为)\s*(\d+)\s*(?:元)?', methodology_lower)
          for limit in hard_limits:
              if int(limit) >= 2000:
                  passed = False
                  errors.append(
                      f"定点药店购药场景的金额往往偏低（单次结算通常不超过几百元），"
                      f"但方法论中硬编码了过大的固定阈值 '{limit}元'。这会导致严重漏判（Recall=0），请改用动态分位数基线。"
                  )
  ```

### 6.5 真实代码反模式案例 4：伴随缺失核查的“单行伪排除反模式”
- **业务情景**：检查“未收取手术治疗费，但直接计收全麻/局麻费用”的异常明细。
- **数据现实**：费用明细表（`fqz_fymx_test`）每一行仅代表一个收费项目。
  - 张三（单号 1001）：第 1 行挂号费，第 2 行阑尾切除手术，第 3 行全身麻醉费（**张三有手术，合法！**）
  - 李四（单号 1002）：第 4 行门诊诊察费，第 5 行局部麻醉费（**李四无手术收麻醉，违规！**）
- **大模型的愚蠢写法**：
  ```sql
  SELECT * FROM 费用明细表 
  WHERE 收费项目 LIKE '%麻醉%' 
    AND 收费项目 NOT LIKE '%手术%';
  ```
  在第 3 行，项目名称是“全身麻醉费”，这 5 个字里当然没有“手术”二字，因此**张三也被当成违规抓了出来**！全省合法的手术患者 100% 全部被误判为违规骗保！
- **正确的跨行子查询写法**：
  ```sql
  SELECT * FROM 费用明细表 
  WHERE 收费项目 LIKE '%麻醉%' 
    AND 结算单号 NOT IN (
        SELECT 结算单号 FROM 费用明细表 WHERE 收费项目 LIKE '%手术%'
    );
  ```
  子查询先挑出做了手术的结算单号 `[1001]`，外层精准放行张三、抓出李四。

---

## 7. 算法原理与底层数据库机制透视

### 7.1 分位数（Quantile / P95）计算原理与开销
- **定义**：将数据由小到大排列，处于特定百分比位置的值（P95 代表全量数据中 95% 均低于此值，代表前 5% 的异常门槛线）。
- **ClickHouse 语法**：`quantile(0.95)(det_item_fee_sumamt)`（近似值）或 `quantileExact(0.95)(...)`（精确值）。
- **为何在 Top-10 场景算分位数是灾难**：
  - `ORDER BY fee DESC LIMIT 10`：数据库仅需在内存中维护大小为 10 的小顶堆，流式扫描单次遍历，时间复杂度 $O(M \log 10)$，内存几近于 0。
  - `quantileExact(0.95)`：必须把全表数亿行数据加载进内存排序或构建直方图，在海量数据下耗时长、内存压力大，且前 10 名必然远高于 P95，先算分位数逻辑完全冗余。

### 7.2 MySQL `ORDER BY ... LIMIT N` 的优先队列堆排序实现
- **实现原理**：当排序列**无索引**且 `LIMIT N` 较小时，MySQL 会触发 **Filesort 优先队列优化（Priority Queue Optimization）**。在内存的 `sort_buffer` 中维护一个大小为 N 的优先队列（堆），每扫入一条新记录仅与堆顶比较，优于堆顶则替换并下沉调整。复杂度从全量排序的 $O(M \log M)$ 降低至 $O(M \log N)$，避免了落盘产生临时文件的磁盘 I/O。
- **验证命令**：
  ```sql
  SET optimizer_trace="enabled=on";
  SELECT * FROM orders ORDER BY amount DESC LIMIT 10;
  SELECT * FROM information_schema.optimizer_trace\G
  ```
  在输出中可观察到 `"filesort_priority_queue_optimization": { "chosen": true }`。
- **三档执行路径对比**：
  1. *第一档（最快）*：排序列有 B+ 树索引，顺着有序叶子节点直接读取前 N 条，时间复杂度 $O(1)$，无需排序，连堆都不用建；
  2. *第二档（次优）*：无索引，LIMIT 较小，走内存优先队列（堆）流式扫描；
  3. *第三档（最慢）*：无索引且 LIMIT/OFFSET 极大（深度分页），堆超出 `sort_buffer_size`，退化为全表排序并切分临时文件做多路外部归并排序（External Merge Sort）。

---

## 8. 多轮对话治理与长链记忆解耦

### 8.1 多轮对话四大致命故障
1. **上下文漂移（Lost in the Middle）**：早期设定的机构编码、人群范围被后续多轮讨论稀释。
2. **试错脏数据污染（State Bleeding）**：上轮尝试失败的报错 Traceback、临时 SQL 被下一轮模型误当作已确认的事实。
3. **工具协议断头（Orphan Tool Message）**：粗暴按行数截断历史消息，导致 `AIMessage(tool_calls)` 与 `ToolMessage(tool_call_id)` 配对失衡，引发 API 400 校验崩溃。
4. **思考模型（Reasoning Models）回放陷阱**：Doubao、DeepSeek-R1 等模型要求回放历史的 assistant 消息携带非空 `reasoning_content`，序列化丢失该字段会触发 400 拒绝。

### 8.2 工程治理四大抓手
- **轮次无副作用清洗补丁（`create_turn_reset_patch`）**：定义在 `state_governance.py`。新一轮启动时，清空单轮临时标记、重置 `sql_query`、`raw_data`、`error_log`、`execution_trace` 和 `retry_count`，仅保留沉淀后的长期底稿 `accumulated_findings`。
- **工具协议守护器（`tool_protocol_guard.py`）**：
  - `ensure_tool_pairing`：强制保证工具调用与返回成对裁剪，绝不产生孤儿消息；
  - `compress_tool_content`：将上一轮动辄数千行的执行结果自动压缩为“[工具执行摘要]：142条记录，总额32.5万”，原始明细存入 `additional_kwargs['_raw_content']`，削减 80% Token。
- **前置白盒重对齐（`Aligner Node`）**：通过指代消解将多轮中的代词（如“这家医院呢？”）还原为自包含命题；明确识别本轮是“下钻追问”、“修正打回”还是“开启新任务”。
- **思考模型消息净化（`sanitize_for_thinking_mode`）**：将历史中不含 `tool_calls` 的纯文本 AIMessage 降级为带有 `[Agent历史分析结果]` 标签的 HumanMessage，保证 100% 接口兼容。

---

## 9. 技能体系 (Skill) 与模型上下文协议 (MCP) 架构对齐

### 9.1 目标岗位（AI 应用架构师）画像分析
- **定位**：非单纯算法微调或 Prompt 编写，而是 **AI 中台 / Agent 基础设施架构师（AI Platform & Infra Architect）**。
- **核心诉求**：将企业散乱的 API、数据库、业务代码与 RAG 检索，通过 **Skill 抽象建模** 与 **MCP 标准协议**，资产化为统一的 AI 技能底座。
- **四大核心考察维度**：
  1. *Skill 抽象建模与编排（权重 40%）*：元数据定义、动态注册发现、依赖拓扑编排、版本管理、回滚机制；
  2. *MCP 集成与网关（权重 25%）*：JSON-RPC 2.0、Resources/Prompts/Tools 三大原语、stdio/SSE 传输层、网关层鉴权限流审计；
  3. *RAG 与工具治理（权重 20%）*：RAG 封装为标准化 Skill 接口、执行沙箱物理隔离、防 Token 膨胀；
  4. *技能级可观测与评测飞轮（权重 15%）*：Skill 级别的调用成功率、P99 延迟、Token 投入产出比、Trace 追踪。

### 9.2 Argus-Agent 项目话术换算对照表

| Argus-Agent 真实模块 | 对应 JD / 架构中台的高大上表达 |
| :--- | :--- |
| `skill_registry` + `permission_manager` | **企业级技能注册中心（Skill Registry）与 RBAC 权限网关** |
| `CORE_CODER_TOOLS` 动态白名单 | **动态技能发现与上下文防膨胀治理机制（Tool Scoping）** |
| `sqlglot` AST + `SQLGuardian` 静态预检 | **具备确定性形式化拦截能力的技能执行安全沙箱（Security Sandbox）** |
| 法规库检索抽象（`query_law_database` 等） | **RAG 检索管道的标准化 Skill 接口封装与资产化** |
| LangSmith 埋点 + Token 追踪 + PII 脱敏 | **技能级别的全链路 Trace 追踪、Token 经济学与可观测飞轮** |
| `FastRouter` + 预置参数化算子 | **高频固定技能的短路直通与混合编排调度引擎** |

### 9.3 现代编码 AI（Codex / Antigravity / Claude Code）海量 Skill 加载机制
- **渐进式披露（Progressive Disclosure）四级加载体系**：
  1. *Level 1（目录常驻）*：初始仅向 System Prompt 暴露 Skill 的极简元数据（Name + Description 触发词），几十个 Skill 仅占数百 Token；
  2. *Level 2（按需阅读）*：模型自主判定命中后，调用 `read_file` 动态阅读对应 `SKILL.md` 正文，用完即走；
  3. *Level 3（树状懒加载）*：Skill 内部的 `references/`、`examples/`、`scripts/` 仅在需要时由模型二次展开；
  4. *Level 4（子代理隔离）*：大型重构、全工程审查等重型 Skill，通过 `invoke_subagent` 委派后台独立进程执行，主会话仅接收最终 Diff，主上下文零污染。

---

## 10. 项目核心源码拓扑与代码映射清单

| 文件路径 | 核心类 / 函数 / 模块 | 核心职责说明 |
| :--- | :--- | :--- |
| `domains/hsa/orchestration/agent_graph.py` | `build_graph()`, `workflow` | 基于 LangGraph 的多 Agent 状态图构建器，包含各节点与条件边连接 |
| `app/core/state.py` | `WorkflowState`, `TaskArtifacts`, Reducers | 框架通用状态与任务中间态（Layer 1 & Layer 2） |
| `domains/hsa/state/case_state.py` | `AuditDomainContext`, `AuditState` | 医保领域上下文与三层组合主图状态（Layer 3） |
| `app/core/state_governance.py` | `create_turn_reset_patch` | 多轮对话轮末/轮首无副作用清洗补丁生成器 |
| `domains/hsa/planning/audit_intent_planner.py` | `AuditIntentPlanner` | 意图抽象规划器，锁定主体客体与 7 大审计任务原型 |
| `app/core/context/gates.py` | `QualityGate` | 自适应质量门控门面（Gate 1 意图门控、Gate 2 语义门控、Gate 3 结果门控） |
| `app/core/intent_validator.py` | `IntentValidator` | 意图-方法论一致性校验器，硬拦截排名基线冲突、药店超大阈值等 |
| `app/core/guardrails/pipeline_gates.py` | `guard_intent_alignment` | Gate 1 意图门控守卫实现（深模块与异常降级放行） |
| `domains/hsa/agents/coder_agent.py` | `AuditCoderAgent` | 审计代码生成智能体，包含 `CORE_CODER_TOOLS` 窄接口与 FastRoute 直通 |
| `domains/hsa/agents/coder_prompt_assembler.py` | `assemble_coder_prompt` | Coder 上下文组装器（含消息压缩、Schema 提示、Neo4j 本体按需加载） |
| `domains/hsa/skills/federated/fast_router.py` | `FastAuditRouter`, `RouteType` | 快速规则路由器，高频已知规则毫秒级短路跳过 LLM |
| `app/skills/security/security.py` | `SQLGuardian` | 生产级 SQL 安全哨兵门面，串联 AST 审计、防注入与分区裁剪 |
| `app/core/memory/vector_adapter_factory.py` | `get_vector_adapter` | `Milvus`（稠密+稀疏混合）/ `Qdrant` / `FAISS` 三后端向量容灾工厂 |
| `app/core/memory/message_sanitizer.py` | `sanitize_for_thinking_mode` | 思考模型消息历史净化器与滑窗压缩器 |
| `app/core/memory/tool_protocol_guard.py` | `ensure_tool_pairing`, 压缩器 | 工具调用协议配对守护与审计证据摘要压缩深模块 |
| `domains/hsa/reporting/audit_metric_evaluator.py` | `AuditMetricEvaluator` | 客观度量对账器，纯代码对数据库原始行进行总额与人次统计 |
| `app/api/egress/policy.py` | `EgressGate` 策略表 | 出站单一通道策略注册表（按来源定级与普通用户/管理员受众隔离） |
| `domains/hsa/configs/schema_registry.yaml` | Schema Registry | 单一事实源数据字典注册表（物理字段取值、注释与枚举映射） |
| `tests/unit/security/test_intent_alignment_guard_red.py` | 单元测试套件 | Gate 1 意图门控红队单元测试（固化典型反模式用例） |
| `tests/unit/test_audit_intent_planner.py` | 单元测试套件 | 意图规划与审计原型锁定的 TDD 测试用例集 |

---

> **给后续阅读此文档的 AI 的建议**：  
> 若要全面理解或重构此项目，请优先从 `domains/hsa/orchestration/agent_graph.py`（调度中枢）、`app/api/egress/policy.py`（出站边界）与 `CONTEXT.md`（领域契约 SSOT）切入；涉及 SQL 安全与门控请查阅 `app/skills/security/security.py` 与 `app/core/context/gates.py`；多轮状态治理直接查阅 `app/core/state_governance.py`。
