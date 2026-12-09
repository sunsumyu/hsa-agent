# SPEC: 工业级多轮会话状态机解耦、指代消解与长链上下文治理规约
## (Multi-Turn State Machine Decoupling, Contextual Query Resolution, and Lifecycle Governance)

- **Triage Label**: `ready-for-agent`
- **Domain Context**: [CONTEXT.md](file:///f:/chain/argus-agent/CONTEXT.md)
- **Architectural References**: DeepAgents State Isolation, Hermes Contextual Coreference Engine, WorkBuddy Intent Router & Matt Pocock Deep Modules

---

## Problem Statement

在医保智能审计系统的实际业务审查中，人类审计专家通过连续多轮对话逐步深挖线索（例如：先全量筛查违规药品，再追问其中金额最高的前三家机构，随后将嫌疑机构记入便签，接着切换到住院主表核查冲正退费，最后要求汇总前序所有线索出具正式审计底稿）。

然而，当前系统在多轮交互下暴露出严重的架构缺陷，导致用户在第 2 轮至第 10 轮的交互中体验极差：
1. **意图锁死与答非所问**：系统内部各处理模块各自独立地在历史消息中翻找问题，且错误地采用正向搜索截获第 1 轮初始提问。导致用户无论在后续轮次中提出什么深入追问或切换什么场景，系统始终固执地重复回答第 1 轮的旧问题。
2. **上下文指代理解崩溃**：当用户使用自然的业务指代（如“其中涉案金额最高的前三家医院是谁”、“针对第一名的医院查处方明细”）时，系统无法解析“其中”、“第一名”所代表的具体实体，导致下游数据库查询条件缺失或产生语义幻觉。
3. **跨场景脏状态串线污染**：单轮查询产生的临时状态（如临时 SQL、结果集、快速规则 ID）未被及时清除，永久残留在全局上下文中。当用户从“费用明细排查”切换到“住院结算退费”时，旧表的性别与药品条件被错误地套用到新表，导致系统陷入无效重试与异常。
4. **终末总结场景触发逃生舱崩溃**：当审计员在最后一轮要求“综合前面各轮的所有发现出具一份阶段性审计底稿”时，系统无法识别该请求属于“认知汇编”而非“数据库查库”，仍然强行调用代码生成器尝试写 SQL 查库，最终因找不到匹配表而报错，触发安全逃生舱输出格式混乱的降级应答。

---

## Solution

借鉴 DeepAgents 双层状态隔离范式、Hermes 上下文展开机制以及 WorkBuddy 任务路由理念，对智能体的上下文生命周期与多轮状态机进行正交解耦改造：

```
[用户当前输入]
       │
       ▼
┌────────────────────────────────────────────────────────┐
│ 1. 上下文指代消解器 (Contextual Query Rewriter)         │
│    - 提取最近轮次业务实体，展开为自包含的独立规范化命题 │
└──────────────────────────┬─────────────────────────────┘
                           ▼
┌────────────────────────────────────────────────────────┐
│ 2. 意图分流路由器 (Task-Type Action Router)            │
│    - 分流: 数据库取证(QUERY) vs 全局出底稿(SYNTHESIS)   │
└──────────────┬───────────────────────────┬─────────────┘
               │ (取证型)                  │ (底稿总结型)
               ▼                           ▼
┌──────────────────────────────┐ ┌───────────────────────┐
│ 3. 隔离轮次上下文 (TurnContext)│ │ 5. 阶段底稿综合装配器  │
│    - 严格独占当前独立意图     │ │    (Report Synthesizer) │
│    - 执行 Plan -> Code -> Exec│ │ - 聚合全轮次 Findings  │
└──────────────┬───────────────┘ └───────────┬───────────┘
               │                             │
               ▼                             ▼
┌────────────────────────────────────────────────────────┐
│ 4. 轮末提交与状态清洗 (Turn Commit & Local Purge)       │
│    - 提炼本轮 Finding 固化至全局会话                   │
│    - 物理清空局部临时变量 (SQL / RawData / FastRoute)   │
└────────────────────────────────────────────────────────┘
```

从用户与架构视角提供完备的系统级解决机制：
1. **单一事实源输入契约**：全系统确立统一的当前轮次解析意图（`current_turn_query`）。在执行流最前端，将当前最新用户指令解析并标准化为自包含命题，废除任何在历史消息中正向猜测提问的脆弱逻辑。
2. **零幻觉指代消解机制**：在进入意图规划前，由轻量指代消解器自动提取上一轮的审计核心实体（如排名前列的医院名称、重点嫌疑人），自动补全当前轮提问的上下文依赖，无需用户机械重复前提。
3. **全局会话与局部轮次状态机解耦**：
   - **全局会话状态（SessionState）**：仅沉淀对话历史、审计便签簿、以及不可变的历轮审计事实发现（`TurnFinding` 序列）。
   - **局部轮次状态（TurnState）**：临时 SQL、原始中间数据、临时快速路由仅在单轮生命周期内有效。引入轮末提交与清洗机制（Turn Commit Hook），当轮报告输出后自动清空局部易变状态，杜绝跨轮次脏数据穿透。
4. **审计底稿汇编型直通通路**：将总结提炼与出具工作底稿识别为一类独立的“认知综合”任务（`SYNTHESIS`）。该分支直接绕过数据库与代码生成器，一键聚合前序所有轮次累积沉淀的审计事实证据，标准化输出符合国家医疗保障行政执法规范的审计工作底稿。

---

## User Stories

1. As an 医保审计稽核员, I want 系统在多轮对话中始终针对我最新发出的指令进行分析, so that 我在后续轮次中的深入追问不会被系统无视或倒退到初始问题。
2. As an 医保审计稽核员, I want 系统能够自动理解“其中总金额最高的三家医院”这类上下文代词, so that 我无需在每一轮对话中反反复复复制粘贴冗长的前提条件与限定词。
3. As an 医保风控专家, I want 系统在第 3 轮写入审计工作便签后，后续轮次能自动识别便签中的重点嫌疑单位, so that 审计调查能够顺畅地形成跨轮次的递进线索闭环。
4. As an 医保风控专家, I want 系统在第 6 轮切换业务场景（如从药品明细核查切换到结算主表）时彻底卸载旧表的过滤规则, so that 系统不会把旧表的性别/药品字段错误地注入到新表的查询中。
5. As an 医保监督长官, I want 系统在第 10 轮收到“汇总出具完整审计底稿”指令时，能够自动汇编前面 9 轮的全部核查事实, so that 我能直接获得一份结构严整、数据详实的工作底稿，而无需人工逐轮翻看对话。
6. As an 医保监督长官, I want 系统在出具总结底稿时不再进行无意义的数据库报错重试或触发逃生舱, so that 审计公文的呈现保持 100% 专业严肃性与即时性。
7. As an 审计系统开发者, I want 系统中关于“当前用户需求是什么”的读取逻辑全局唯一且确定, so that 任何新加入的 Agent 节点都能通过标准接口直接获取准确意图，绝不再出现正向或反向遍历索引混淆的低级 Bug。
8. As an 审计系统开发者, I want 单轮执行产生的中间 SQL 和原始数据在轮次结束后自动归档并清空, so that 下一轮的逻辑永远运行在干净纯净的状态切片中，杜绝跨场景脏数据污染。
9. As an 架构评审人员, I want 连续 10 轮甚至 30 轮交互后的 Token 增长保持平稳受控, so that 系统不会因为历史载荷无节制堆叠而发生爆仓截断或上下文雪崩。
10. As an 系统运维人员, I want 具有相同业务实质的口语化变体在多轮对话中能够秒级命中 L0.5 意图缓存, so that 系统在面对专家复核确认时能够实现 0ms 直通，大幅节约大模型计算成本与网络调用开销。
11. As an 质量保证工程师, I want 拥有专门的 10 轮端到端多轮会话基准测试用例集并纳入自动化 CI, so that 任何针对上下文或记忆模块的代码重构都能在 2 秒内得到完整性回归验证。
12. As an 医保数据合规官, I want 系统在多轮交互中保存的全部 Findings 具备明确的轮次与时间戳溯源证据, so that 每一项审计结论都能向上穿透回最初发起查询的用户原话与执行 SQL。
13. As an 医保稽查组长, I want 在多轮对话中随时查看当前累积的全部违规总金额与总涉及人次, so that 我能实时掌握整个案件的涉案规模。
14. As an 医保稽查人员, I want 系统在面对空集查询（合规或无异常）时将零发现确认为合规事实并记入底稿, so that 最终出具的底稿既包含违规证据也包含合规排查的免责证明。
15. As an 安全审计专家, I want 系统在跨轮次对话中杜绝任何 SQL 注入或凭据泄露风险, so that 多轮会话的展开与重写不会突破系统现有的神经符号安全门禁。

---

## Implementation Decisions

### 1. 契约模型设计与类型规范

采用不可变的领域审计凭证模型与严格隔离的状态架构（源自前期多轮原型设计）：

```python
class TurnFinding(BaseModel):
    """单轮审计发现的不可变事实凭证"""
    turn: int
    user_query: str
    resolved_query: str
    target_tables: List[str]
    core_sql: Optional[str] = None
    affected_count: int = 0
    involved_amount: float = 0.0
    key_entities: List[str] = Field(default_factory=list)
    summary_conclusion: str
    timestamp: str

class AuditSessionState(TypedDict):
    """全局持久会话状态与单轮独占瞬态模型"""
    session_id: str
    messages: List[BaseMessage]
    accumulated_findings: List[TurnFinding]
    audit_notes: List[str]
    
    # ── 轮次独占瞬态字段 (Turn-Level Transient State，轮末强制清理) ──
    current_turn_query: str       # 经过消解后的当前轮自包含命题
    turn_type: str               # QUERY | SYNTHESIS | RECALL
    turn_sql: Optional[str]
    turn_raw_data: Optional[str]
    turn_fast_route_id: Optional[str]
    retry_count: int
```

### 2. 状态清洗与提交生命周期 (Turn Commit Hook)
- 在智能体工作流的末尾（最终报告渲染完成并准备返回给用户前），设立确定性接缝 `turn_commit_hook`：
  1. 将当轮计算得到的 `current_turn_query`、`turn_sql`、客观度量数字（`hard_count`, `hard_sum`）以及报告结论固化封装为 `TurnFinding`，原子性追加至全局 `accumulated_findings`；
  2. 将单轮中间变量 `turn_sql`、`turn_raw_data`、`turn_fast_route_id` 显式重置为 `None`；
  3. 将单轮重试计数 `retry_count` 归零，为下轮调用提供纯净的容器环境。

### 3. 上下文指代消解器 (Contextual Query Rewriter)
- **挂载接缝**：位于系统总图的输入预处理最前沿（`ALIGNER` 阶段）。
- **处理规则**：
  - 检查输入提问是否包含指代代词（`其中`、`上述`、`该医院`、`这家机构`、`排名第一`、`上一轮`）；
  - 若无代词：直接采用原提问作为标准命题；
  - 若包含代词：基于 `accumulated_findings[-1]` 中的核心实体列表（`key_entities`）或审计便签簿内容，进行轻量级语义展开与实体替换，输出自包含的独立命题（Self-Contained Query）；
  - 展开结果统一写入单一事实源 `current_turn_query`，下游所有智能体（规划器、代码生成器、验证器）一律只读取该字段。

### 4. 任务意图路由器 (Task-Type Action Router)
- **分流机制**：
  - 若命题属于汇总、出具审计底稿或综合报告，标记为 `SYNTHESIS`；
  - 若属于查询历史便签记录，标记为 `RECALL`；
  - 若属于常规数据筛查与关联取证，标记为 `QUERY`。
- **旁路直通**：
  - 针对 `SYNTHESIS` 意图，执行流直接分流至专门的 `ReportSynthesizer` 汇编器，直接读取 `accumulated_findings` 并按国家规范格式渲染工作底稿，彻底切断对底层数据库生成与执行链路的无效调用。

---

## Testing Decisions

### 1. 外部黑盒行为测试原则 (External Behavior Only)
- 严禁测试函数内部循环变量、中间指针或私有缓存的存活状态；
- 只针对系统最高对外接缝进行输入与输出断言：向系统依次推送 10 轮交互指令，断言系统每一轮返回的文本回答是否严格满足该轮业务预期：
  - 第 1 轮：必须返回男性妇科违规的总体记录数与涉案总金额；
  - 第 2 轮：必须返回涉案金额最高的前三家医疗机构名称及金额；
  - 第 3 轮：必须确认便签记录成功；
  - 第 6 轮：必须切换为结算主表的冲正分析，不包含药品表字段；
  - 第 10 轮：必须输出包含全部前序轮次违规事实汇总的标准审计工作底稿。

### 2. 测试接缝设计 (Test Seam)
- **最高测试接缝（Primary Seam）**：`workflow.ainvoke(state)`。
  - 这是整个多轮对话系统的最高执行接缝。输入 `state` 包含累计消息和元数据，输出包含更新后的状态和最终用户可见的 `AIMessage`。全套 10 轮基准均在此接缝运行。
- **纯变换辅助接缝（Pure Transformation Seam）**：
  - `ContextualQueryRewriter.resolve(history_findings, query) -> str`：验证纯代词展开函数的确定性。
  - `ReportSynthesizer.synthesize(findings) -> str`：验证无副作用的纯文本底稿装配逻辑。

### 3. 测试套件与先例 (Prior Art)
- **端到端基准测试**：`scripts/run_multiturn_interactive_benchmark.py`。
- **现有测试先例**：
  - `tests/eval/test_multiturn_context_and_memory.py`（多轮上下文与工作记忆回归）；
  - `tests/unit/test_cache_alignment_and_normalization.py`（缓存确定性对齐单元测试）。

---

## Out of Scope

1. **跨物理机器分布式 Session 状态强一致共享**：当前规范聚焦于单实例及多工作进程内的会话状态隔离与多轮治理，跨分布式物理集群的集中式状态存储复用既有的 Redis 探针与缓存机制，不在此规范中引入重量级分布式协议。
2. **多模态图形化图表渲染**：审计底稿的呈现严格采用标准 Markdown 表格与文字公文样式，暂不在此规范中引入动态 ECharts/SVG 等图形渲染逻辑。

---

## Further Notes

- 本技术规范严格遵循 [CONTEXT.md](file:///f:/chain/argus-agent/CONTEXT.md) 中的“单一事实源”、“客观度量与报告对账”铁律。
- 实施此规范后，系统将彻底消除正向贪婪遍历导致的意图锁死缺陷，使 Argus-Agent 成为具备真正工业级多轮深挖能力的医保智能审计系统。
