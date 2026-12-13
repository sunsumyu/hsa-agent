<!-- implemented / superseded in topology -->
# 规范文档：认知流水线轻量化重构与 Token 消耗治理 (Cognitive Pipeline Slimming & Fast-Path Spec)

> [!NOTE]
> **现行实现说明**：直通与模板快路已落地于 `ALIGNER`（`SYNTHESIS/RECALL/NOTE/CHITCHAT` 直接分流至 `REPORTER`）与 `domains/hsa/agents/fast_route_executor.py`（未单独新增 `FAST_CODER` 图节点）；报告渲染与零 LLM 结论直出见 `domains/hsa/reporting/report_renderer.py` 与 `fast_route_conclusion.py`；现行基准脚本为 `scripts/run_v6_user_perspective_benchmark.py`。

## Problem Statement

作为医保智能审计系统的运维专员与业务审计师，当前在执行简单的医保指标普查统计（例如“统计全省开具‘保妇康栓’的发生费用明细总笔数与总金额”）时，系统端到端执行了多达 6 次大模型调用，单 Case 消耗了高达 36,000+ Tokens，响应耗时超过 5 分钟。

从使用者视角来看：
1. **响应极其缓慢**：一个明确的统计问题需要经历漫长的多角色接力等待；
2. **算力成本居高不下**：虽然单次国产模型单价较低，但随着全省用例规模扩大，单 Case 3.6 万 Token 的消耗将带来巨大的 Token 配额浪费与并发拥堵；
3. **架构过度设计 (Pipeline Over-Engineering)**：系统无视业务问题的复杂度差异，无论简单查询还是复杂欺诈团伙分析，均一刀切地执行重量级的全套规划、双重生成、重复渲染和级联裁判。

---

## Solution

遵循 Matt Pocock 深模块设计哲学（Narrow Interface, Deep Implementation）与认知解耦防腐原则，对整个审计执行流实施**“双轨制自适应路由（Fast-Path / Heavy-Path）”**与**“生成职责去重聚合”**：

1. **引入单表指标 Fast-Path（直通模式）**：
   对于单实体、单表聚合普查类确定性问题，路由器自动识别并直通 Coder，跳过重量级长文本 Planner，实现“一次思考 + 工具调用 + 物理执行”单轮闭环。
2. **Planner 结构化压缩与剪枝**：
   当确实需要 Heavy-Path（复杂多表关联、时序重叠、手术分解套收）时，严格限制 Planner 输出为精简结构化 JSON 规范，杜绝生成长达 4K Token 的自然语言长文，阻断前序上下文对后序节点的滚雪球膨胀。
3. **消除 Coder 与 Reporter 的双重渲染**：
   废除“Coder 解读数据生成报告后，Reporter 再调用独立大模型重写报告”的双重浪费。物理结果回传后，直接由确定性代码模板与 Coder 上下文就地装配标准报告，彻底剔除独立的 Reporter LLM 调用。
4. **Booster 语义裁判按需激活**：
   在单表客观统计且物理数据完全对齐的场景下，基于静态事实校验直接放行，仅在包含推理性违规认定的高风险场景触发 LLM 语义裁判。

通过该方案，单表标准普查用例的大模型调用次数从 **6 次降至 1~2 次**，单 Case Token 消耗从 **36,000+ 骤降至 2,000 ~ 4,000 Tokens**（降幅 >88%），耗时从 300 秒缩短至 15~30 秒。

---

## User Stories

1. As an 医保审计分析师, I want 系统在收到简单的单药品/单耗材明细统计需求时能够瞬间给出确切数字, so that 我无需等待数分钟即可快速完成普查排查。
2. As an 医保审计分析师, I want 系统在输出普查报告时直接以底层 ClickHouse 真实汇总数字为依据, so that 审计报告绝不掺杂二次大模型重写导致的幻觉偏差。
3. As an 系统运维工程师, I want 单用例的 Token 消耗控制在 3,000 Tokens 以内, so that 每天运行数万次全省规则扫描不会耗尽 API 配额或产生高额账单。
4. As an 规则开发者, I want 系统能够智能识别“简单指标普查”与“复杂欺诈对抗”，并自动分流至不同的执行路径, so that 架构既能保持应对复杂违规的深推理能力，又具备处理海量简单查询的高吞吐能力。
5. As an 审计系统监督员, I want 系统即使在走轻快直通模式时，依然维持静态 AST 语法树拦截与数理矛盾检测（Neuro-Symbolic Gate）, so that 安全防御与防腐能力绝不因流水线变薄而妥协。
6. As an 平台架构师, I want 消除 Coder 节点与 Reporter 节点的重复大模型调用, so that 模块间职责单一且不发生同质化冗余推理。
7. As an 系统运维工程师, I want 规划器（Planner）只输出高密度的结构化决策而非长篇空话, so that 后续执行节点输入的上下文不会发生指数级滚雪球膨胀。
8. As an 质量保障专员, I want 所有的轻量化优化都在既有的外部单一高层接缝下完成且向后兼容, so that 现有的 11 个 V5 基准测试用例能在零修改评测代码的前提下无缝跑通并全部通过。

---

## Implementation Decisions

### 1. 架构级最高接缝（The Single Highest Seam）
- **唯一测试与交互接缝**：整个流水线继续以 `workflow.ainvoke(state)` 作为最高也是唯一的对外集成接缝。外部调用方传入初始用户 Prompt，传出最终结构化报告与指标。所有的路径分流、节点合并、Prompt 裁剪均深埋在接缝之后（Narrow Interface, Deep Implementation）。

### 2. 双轨执行流路由契约（Dual-Track Adaptive Routing）
- **Fast-Path 判定准则**：
  若用户的审计意图属于“单药品/项目明细统计”、“单机构发生金额核实”、“区间敏感金额普查”或“特定字典表检索”，且无需多表跨行对撞或复杂子查询：
  - 路由状态机直接进入 `FAST_CODER` 节点；
  - 旁路跳过 `ALIGNER`（由快速语义提取器在代码层完成）与 `PLANNER`（无需重度架构规划）；
  - 单轮生成精准 SQL 工具调用，获取物理数据后直接生成标准结构化报告。
- **Heavy-Path 触发准则**：
  仅当涉及多主体时序重叠、手术分解套收联合核验、伴随项目缺失 cross-row 关联或药贩子欺诈团伙网络时，才进入完整的重型规划链条。

### 3. Planner 结构化收敛与硬预算限制
- 废弃当前 Planner 输出多千字自然语言解释的行为；
- 对 Planner 强制施加 JSON Schema 契约与 Token 上限（预算限制 <= 512 Tokens），仅输出：
  - 目标主表与关联表列表
  - 过滤实体与业务范围
  - 预期聚合维度与指标字段
  - 违规原型枚举分类
- 彻底斩断由 Planner 导致的后续 Coder 阶段 4,000+ Tokens 的输入污染。

### 4. 消除双重渲染（Coder 与 Reporter 职责解耦与合并）
- 当 Coder 轮次执行 SQL 成功后，状态中已经具备了完整的字段、维度、行数与总金额。
- 引入**确定性报告渲染装配器**：优先基于 Coder 回传的核心数据与领域原型元数据直接组装标准医保专项稽核 Markdown 报告；
- 只有在极特殊的多分支对比或复杂团伙图谱分析时，才按需激活 LLM 文本润色，彻底消除普通统计场景中独立的 Reporter LLM 调用。

### 5. 符号门禁与语义裁判的轻量化分级
- **一级防御（纯代码）**：静态 AST 矛盾检测、只读权限门控、恒假逻辑拦截始终 100% 运行，零 Token 消耗；
- **二级防御（Booster LLM）**：仅在“检出记录数 > 0 且结论文本中出现了非 SQL 投影字段的定性归责词汇”时触发，在单表无异常或全量普查场景中完全 bypass。

---

## Testing Decisions

### 1. 外部黑盒行为契约测试
- 测试必须且只能在单一最高接缝 `workflow.ainvoke(init_state)` 上进行；
- 严禁测试内部节点的中间消息或实现细节（如断言特定 prompt 字符串或特定内部函数调用）；
- 核心断言指标：
  1. **物理真值准确率**：检出记录数与金额必须与物理 ClickHouse 100% 一致（Recall = 100%, Precision = 100%）；
  2. **Token 消耗门限**：单表普查用例单次运行消耗的总 Token 必须 <= 4,000 Tokens；
  3. **调用轮次门限**：单表普查用例全链路模型调用次数 <= 2 次。

### 2. 回归测试基准（Prior Art）
- 现有的 `scripts/run_v5_user_perspective_benchmark.py`（包含 11 个真实用户视角场景）作为唯一黄金回归测试套件。
- 优化后的流水线必须在 11 个用例上保持当前 100% 的准确率基线，且总耗时与总 Token 消耗呈数量级下降。

---

## Out of Scope

1. **不修改底层 ClickHouse 数据库与物理表结构**：所有优化纯粹针对智能体流水线自身，绝不修改底表的索引或字段。
2. **不降低安全防御等级**：绝不为了减少 Token 而减弱对 DROP/ALTER 等危险 SQL 的 AST 静态拦截。
3. **不改变现有的客观对账度量标准**：对账依旧遵循 `AuditMetricEvaluator` 的严格聚合与真值对账口径。

---

## Further Notes

- 该重构契合项目的 `CONTEXT.md` 领域防腐哲学（单一事实源、神经符号门禁、Pocock 窄接口深实现）。
- 实施后，Argus-Agent 将具备企业级高并发运行能力，彻底摆脱传统多 Agent 级联方案普遍存在的“Token 爆炸”与“延迟雪崩”顽疾。
