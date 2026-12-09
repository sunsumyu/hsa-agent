# 医疗审计智能体 (Argus / HSA-Agent) 项目深度分析报告 (更新版)

结合项目最新两天的规划文档（`architecture_optimization_plan.md` 和 `enterprise_dynamic_threshold_strategy.md`）以及早期的架构白皮书，Argus (HSA-Agent) 项目目前正在经历向 **“企业级架构 V2.0”** 的全面演进。

## 1. 项目整体定位演进

早期的架构主要解决了“大模型生成 SQL 经常报错（语法错误、幻觉表名字段）”的物理执行问题（借助 `SQLGuardian` 和 `SchemaManager`）。
而**最新的演进（V2.0）重点在于解决“大模型语义理解偏差（Semantic Drift）”和“业务场景精细化适配”的问题**。典型的痛点是：用户要的是“排名前 100 的异常案件（Ranking）”，大模型却理解成了“大于某个基线的频次统计（Aggregation）”。

## 2. 企业级架构 V2.0 四层解耦设计

最新规划将原有的 `LangGraph` 状态机重新梳理为严密的四层架构，增加了层与层之间的“硬性防线（Gates）”：

### Layer 1: 意图理解层 (Intent Understanding)
*   **新增组件 `Query Classifier`**：摒弃让大模型自由发挥，而是直接将用户问题分类为 RANKING（排名）、AGGREGATION（聚合）、THRESHOLD_FILTER（阈值筛选）、COUNT_BASED（计数）等类别。
*   **`Threshold Decision Engine` (动态阈值决策引擎)**：针对不同业务场景自动应用不同的统计阈值分位数。例如“药店购药”自动使用 P95 动态分位数过滤，“住院就医”可能会使用 P90 或固定阈值 10000 元。

### Layer 2: 语义校验层 (Semantic Validation) - [最新核心重点]
*   **`Intent Validator` (Gate 1)**：强制校验意图分类与 Planner 生成的执行方法论是否一致（如：排名类查询绝对不应该有“先计算基线”的方法论）。
*   **`SQL Semantics Checker` (Gate 2)**：不仅做 AST 安全过滤，还做业务语义过滤。例如：强制拦截排名类查询中使用 `GROUP BY`，或者拦截将金额字段作为 `GROUP BY` 的违规逻辑。
*   **`Result Intent Matcher` (Gate 4)**：在最后出具报告前，通过规则校验最终返回的数据是否符合用户的原始意图要求（如是否包含核心字段、金额排序是否正确等）。
*   **`History Context Filter`**：修正了早期版本的“经验污染”问题，加入了过期经验衰减 and 业务场景不匹配降权机制，防止错误的经验便签污染新一轮的上下文。

### Layer 3: 执行控制层 (Execution Control)
*   **`Enhanced Critic Agent` (多维度自愈专家)**：不仅能在 SQL 执行报错（如 Group By 报错）时自愈，还能在遭遇“意图偏差”、“结果与意图不匹配”、“SQL 语义错误”时进行逐层拦截与多次重试。
*   **`Orchestrator`**：用于调度复杂的重试控制流。如果三次修正依然失败，会触发 Escape Hatch，降级输出受限报告。

### Layer 4: 可观测性层 (Observability)
*   增加了 `Decision Logger` 和 `Trace Aggregator`，可以结构化记录系统选择某种特定阈值分位数的理由，以及每次修正动作的审计轨迹。

## 3. 最新的技术突破：动态阈值策略 (Dynamic Threshold Strategy)

早期的项目对于“金额过大”、“频次过高”往往采用统一的硬编码规则或简单的分位数。最新的 `enterprise_dynamic_threshold_strategy.md` 揭示了系统在这方面的极大成熟度：

1.  **业务场景探测 (Business Context Detector)**：自动识别当前查询的是定点药店（PHARMACY）、门诊（OUTPATIENT）还是住院（INPATIENT）。
2.  **动态分位数调度**：药店金额低，系统自动用 P95 抓异常；住院金额本身高且宽泛，系统自动用 P90 或搭配硬门槛拦截。
3.  **Phase 1 自动化基线计算**：在拼接最终 SQL 前，自动在后台对 18GB 大表进行 `SELECT quantile(0.95)(medfee_sumamt)` 的先行计算，然后将算出的**确切物理基准值（如 328.5 元）**无缝灌入 Agent 的上下文，从而彻底解决了大模型对数值大小没有真实感的问题。

## 4. 总结与展望

Argus 系统已经度过了“让 LLM 跑通业务 SQL”的最初阶段。最近几天的文档显示，工程团队正将大量算力开销从“宽泛的生成”转向了**“生成前的精准分流 (Classifier) ”**和**“生成后的多级语义门控 (Gates)”**。
这种设计思路极具代表性，它是医疗及金融等**零容错领域**落地 Agent 技术的最佳实践——即**“用 LLM 的泛化能力做路由 and 转化，用 Python 物理代码做边界锁死”**。
