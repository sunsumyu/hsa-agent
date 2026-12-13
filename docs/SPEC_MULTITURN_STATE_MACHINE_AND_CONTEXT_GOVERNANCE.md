# SPEC-227: 工业级多轮会话状态机解耦、指代消解与长链上下文治理规约
## (Industrial Multi-Turn State Machine Decoupling, Contextual Query Resolution, and Lifecycle Governance)

- **状态**: 已落地（核心机制已实现）
- **现行代码映射**: 状态字段定义于 `domains/hsa/state/case_state.py`（`AuditState`）与 `app/core/state.py`（`WorkflowState`），轮次重置补丁与提交钩子位于 `app/core/state_governance.py`（`create_turn_reset_patch`）与 `domains/hsa/reporting/turn_lifecycle.py`（`create_turn_commit_patch`）；回归测试见 `tests/unit/test_coreference_and_state_machine.py`、`tests/unit/reporting/test_turn_lifecycle_red.py` 与 `scripts/run_adversarial_multiturn_benchmark.py`。
- **参考架构**: DeepAgents, Nous Hermes Coreference Engine, WorkBuddy Context Governor & Matt Pocock Deep Modules Philosophy
- **相关领域术语**: [CONTEXT.md](file:///f:/chain/argus-agent/CONTEXT.md)

---

## Problem Statement

在当前多轮交互基准实测（10 轮连续审计对话）中，医保智能审计 Agent 暴露出四个深层次的系统性架构缺陷，直接导致除第 1 轮外的所有后续交互全部发生“答非所问、意图锁死与场景漂移”：

1. **意图提取单一事实源 (SSOT) 破裂与正向贪婪遍历缺陷**：
   - 系统内部多个核心节点（语义漏斗、规划器、代码生成器、报告渲染器）各自采用 ad-hoc（随手编写）的方式在历史消息列表 `messages` 中翻找用户提问。各节点均采用正向迭代并贪婪返回首个匹配项：
     ```python
     for msg in messages:
         if is_human(msg):
             user_input = msg.content
             break  # 致命：永远只截获第 1 轮的初始提问
     ```
   - 在多轮交互中，追加在消息链末尾的最新提问被全链路完全无视，导致第 2 轮至第 10 轮系统完全沉浸在第 1 轮的旧问题中无法自拔。

2. **会话级状态 (Session State) 与轮次级状态 (Turn State) 生命周期的严重混淆**：
   - 系统采用扁平化的单一 State 结构，单轮产生的临时执行结果（如本轮 SQL、原始结果集 `raw_data`、快速路由标识 `fast_route_id`、错误计数）被永久保存在全局状态中，缺少显式的“轮次生命周期清洗契约（Turn Lifecycle Purge Hook）”。
   - 导致第 2 轮哪怕用户切换到完全不同的业务场景（如从费用明细切换到住院结算主表），系统依然残留着第 1 轮的静态规则标识与脏 SQL，引发执行混乱。

3. **缺少上下文指代消解机制 (Coreference Resolution Deficiency)**：
   - 人类专家在连续对话中必然使用自然代词与前缀依赖（如“其中总金额最高的三家机构”、“针对这家医院查明细”）。
   - 系统缺乏前置上下文消解模块，下游 SQL 生成器要么因代词无法理解而发生语法幻觉，要么因只能看单轮问题而丢失关键的前置过滤主干。

4. **动作意图粗暴归一导致的末轮逃生舱崩溃 (Lack of Synthesis Action Routing)**：
   - 系统未区分“数据取证轮（Data Extraction Turn）”与“认知汇编/出底稿轮（Meta Synthesis Turn）”。
   - 当第 10 轮用户要求“综合前 9 轮的发现出具阶段性审计底稿”时，系统仍死板地强行调用代码生成器尝试拼凑数据库 SQL，因无法对齐单一物理表而触发安全逃生舱，输出了毫无底稿内容的错误降级报告。

---

## Solution

借鉴 **DeepAgents**、**Hermes Agent** 与 **WorkBuddy** 的前沿设计，全面重构多轮会话状态机与上下文治理体系，在保持向后兼容的前提下确立四大工程化支柱：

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

1. **确立 `current_turn_query` 单一事实源契约 (SSOT Input Contract)**：
   - 框架层在每轮会话开始时，严格将经过消解后的最新指令注入唯一的 `state["current_turn_query"]`。
   - 彻底废除各业务节点中任何正向/逆向遍历 `messages` 猜测用户意图的代码，所有节点只消费统一契约接口。

2. **前置轻量级指代消解器 (Contextual Query Rewriter)**：
   - 借鉴 Hermes 架构，在规划前置入轻量规则/消解器，将包含“其中”、“上述”、“这家医院”等代词的提问，秒级自动拼接为自包含的独立业务命题（Self-Contained Goal），下游代码生成器不再背负多轮指代包袱。

3. **两层状态机解耦与轮次清洗钩子 (Session vs Turn Lifecycle Management)**：
   - **SessionState（全局长期）**：只保留历史聊天自然流、累积审计发现列表（`accumulated_findings`）、持久化便签（`audit_notes`）。
   - **TurnState（局部单轮）**：每轮独占 `turn_sql`、`turn_raw_data`、`turn_fast_route_id`。每轮执行完毕后，提炼单轮关键指标并持久化为结构化 `TurnFinding`，局部变量随轮次结束物理销毁，杜绝脏状态穿透到下一轮。

4. **审计底稿汇编型意图直通 (Synthesis Action Bypass)**：
   - 借鉴 WorkBuddy 架构，将“全局总结/出底稿”识别为纯认知汇编任务。直接旁路底层数据库调用，从全局 `accumulated_findings` 中一键聚合前序所有轮次的违规机构、涉及人员、涉案金额与合规扫描证明，直接输出国家标准的合规审计工作底稿。

---

## User Stories

1. As an 医保审计稽核员, I want 系统在多轮对话中永远针对我最新发出的指令进行分析, so that 我在后续轮次中的深入追问不会被系统无视或倒退到初始问题。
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

---

## Implementation Decisions

### 1. 契约模型设计与类型规范

```python
# 核心数据模型契约 (不绑定易变路径，集中管理领域接缝)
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
    """全局持久会话状态 (Session-Level State)"""
    session_id: str
    messages: List[BaseMessage]
    accumulated_findings: List[TurnFinding]
    audit_notes: List[str]
    
    # ── 轮次独占瞬态字段 (Turn-Level Transient State，轮末必清理) ──
    current_turn_query: str       # 经过消解后的当前轮自包含命题
    turn_type: str               # QUERY | SYNTHESIS | RECALL
    turn_sql: Optional[str]
    turn_raw_data: Optional[str]
    turn_fast_route_id: Optional[str]
    retry_count: int
```

### 2. 状态清洗与提交生命周期 (Turn Commit Hook)
- 在 `AgentGraph` 的末尾（`REPORTER` 或 `CONSOLIDATOR` 执行完毕后），引入确定性接缝 `turn_commit_hook`：
  1. 将本轮的 `current_turn_query`、`turn_sql`、计算出的 `hard_count`、`hard_sum` 以及最终回答打包为 `TurnFinding`，追加写入 `accumulated_findings`；
  2. 将 `turn_sql`、`turn_raw_data`、`turn_fast_route_id` 物理重置为 `None`；
  3. 将 `retry_count` 归零，为下一轮交互提供干净的执行容器。

### 3. 上下文指代消解器 (Contextual Query Rewriter)
- **接入点**：位于 `ALIGNER` 阶段的最前沿。
- **消解逻辑**：
  - 检查当前指令中是否存在上下文代词（`其中`、`上述`、`该医院`、`这家机构`、`排名第一`、`上一轮`）；
  - 若无代词：直接输出当前原指令；
  - 若包含代词：读取 `accumulated_findings[-1]` 或便签中的关键实体名称，直接替换/展开形成独立问题；
  - 将展开结果注入 `state["current_turn_query"]`。

### 4. 任务意图路由器 (Task-Type Action Router)
- **意图判定规则**：
  - 若 `current_turn_query` 命中“底稿”、“审计工作底稿”、“综合报告”、“汇总前序发现”等关键词，标记为 `SYNTHESIS`；
  - 若命中“便签记了什么”、“第X轮提到了谁”，标记为 `RECALL`；
  - 常规数据排查标记为 `QUERY`。
- **分支执行**：
  - `SYNTHESIS` 意图：直接导向专门的 `ReportSynthesizer` 节点，聚合 `accumulated_findings` 中的全部客观数据，一键排版输出，不再调用 Coder 和 ClickHouse 数据库。

---

## Testing Decisions

1. **坚持外部黑盒行为测试（External Behavior Only）**：
   - 不测试内部正向/反向循环的具体变量名，只测试端到端行为：在 10 轮递进交互中，断言每一轮返回的回答是否匹配当轮提出的具体要求（如第 2 轮必须返回机构排名、第 6 轮必须查询结算主表、第 10 轮必须输出包含各轮条目汇总的完整底稿）。

2. **单元隔离测试集设计**：
   - `test_query_coreference_rewriter.py`：测试各种包含代词（“其中”、“该单位”、“第一名”）的输入能否被准确展开为自包含命题；
   - `test_turn_state_lifecycle_purge.py`：测试单轮执行结束后，临时变量是否被 100% 物理清空，下轮启动时是否无旧状态残留；
   - `test_report_synthesizer.py`：传入多条 Mock Findings，测试一键聚合输出符合国家审计公文标准的底稿 Markdown 文本。

3. **基准回归先例（Prior Art）**：
   - 参考现有的 `test_cache_alignment_and_normalization.py` 与 `run_multiturn_interactive_benchmark.py`，构建自动化流水线执行。

---

## Out of Scope

1. **分布式跨机器 Session 共享锁**：本规约聚焦于单节点与微服务容器内的多轮状态机治理，跨节点 Redis 分布式协同复用已有的轻量探针机制，不在此规范中引入重量级 Paxos/Raft。
2. **多模态图表自动可视化渲染**：审计底稿中的图表生成统一采用文本表格与 Markdown 表现，不在此规约中扩展复杂前端图元编译。

---

## Further Notes

- 本规范与 [CONTEXT.md](file:///f:/chain/argus-agent/CONTEXT.md) 中的“单一事实源”、“客观度量与报告对账”原则保持绝对一致。
- 实施后将彻底解决多轮评测中“从头到尾只回答第 1 轮”的致命缺陷，使得 Argus-Agent 具备与人类审计专家连续深度对话交互的真正工程化能力。
