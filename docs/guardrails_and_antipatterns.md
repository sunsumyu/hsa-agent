# Argus-Agent 认知解耦、SQL 防腐门禁与反模式细则

> 核心领域术语表见 [`../CONTEXT.md`](../CONTEXT.md)；仓库总宪见 [`../AGENTS.md`](../AGENTS.md)。本文件承接原 `CONTEXT.md` §2 的架构与 SQL 校验细则（无损迁出）。

## 1. 主客体与物理字段 SQL 规则

- **主体正向约束**：主体筛选条件必须以正向方式写入 `WHERE` 子句（如女性专属项目排查男性时写 `gend = '1'` 或 `gend LIKE '1%'`；因物理字段尾部可能含制表符，优先使用前缀匹配 `LIKE '1%'` / `LIKE '2%'`），严禁将客体特征泛化为 `gend NOT LIKE '1%'` 排除主体。
- **退费与负数流水**：退费明细表现为 `det_item_fee_sumamt < 0`，且数量字段 `cnt` 可能为负数，严禁直接当成聚合计数或漏判冲正流水。
- **伴随缺失与分解收费粒度**：伴随缺失核查必须在就诊/结算粒度（`setl_id` / `mdtrt_id`）通过 `NOT IN`、`NOT EXISTS`、`LEFT JOIN ... IS NULL` 或分组计数 `HAVING count(DISTINCT hilist_name) > 1` 跨行对撞，严禁在单条明细 `WHERE` 中同时匹配互斥子项或施加伴随否定。
- **药贩子异常聚合**：必须在参保人维度（`GROUP BY psn_no` 或 `psn_no, toDate(setl_time)`）聚合频次、总额与机构数门限，严禁对明细流水施加 `LIMIT` 截断或 `WHERE cnt > 100`。
- **原型注册收敛**：审计任务原型映射与目标表提示统一由 `ArchetypeRegistry` 与 `SceneTableSelector` 收敛，不散落硬编码关键词。

## 2. 认知与防腐架构术语 (Cognitive & Guardrail Architecture)

### 2.1 认知解耦 (Cognitive Decoupling / Plan-and-Solve)
- **定义**：将大模型的推理链路在时间与角色上明确切分为两个独立阶段：
  - **意图规划阶段 (Intent Planning)**：只做业务逻辑分析，明确锁定 `AuditIntent`（`audit_subject` 谁是违规主体、`violation_feature` 什么是违规行为、`AuditArchetype` 属于哪种逻辑类型），绝不编写具体 SQL 代码。
  - **语法合成阶段 (SQL Synthesizing / Coding)**：将已锁定的结构化意图结合数据库 Schema Registry 翻译为具体 ClickHouse 查询。

### 2.2 恒假互斥逻辑 (Contradiction Predicate)
- **定义**：布尔逻辑中的矛盾式（Contradiction），即在同一作用域内对同一属性施加了交集为空的过滤条件。
- **典型形态**：
  - 二元枚举全排除：`col NOT LIKE '1%' AND col NOT LIKE '2%'`（在二元枚举字段中导致全表排除）。
  - 同一标量等值冲突：`col = 'A' AND col = 'B'`。
  - 正反直接否定矛盾：`col = 'A' AND col != 'A'`。
  - 空值直接矛盾：`col IS NULL AND col IS NOT NULL`。
  - IN 列表与单值冲突：`col IN ('A') AND col = 'B'` (其中 B 不在 IN 列表中)。
  - 数值/日期区间倒置矛盾：`col > 1000 AND col < 100`（下限大于上限，解集为空）。
- **防腐铁律**：必须在静态 AST 语法树层由确定性规则拦截，严禁穿透到物理数据库中产生虚假空集。

### 2.3 反思自愈环 (Reflection Loop / Evaluator-Optimizer)
- **定义**：基于 Reflexion 范式的闭环质量优化机制。
- **组成**：
  - **评审员 (Critic / Evaluator)**：拥有独立于执行者的审查视角，在查询返回 0 行或触发静态警告时评估是否因主客体颠倒所致。
  - **短期记忆 (Memory)**：保存失败的 SQL 与具体的诊断反馈（Diagnostic Feedback）。
  - **自愈步进 (Refinement)**：模型依据带诊断记忆的提示词在同会话中进行一次定向纠错。

### 2.4 单一事实源枚举契约 (Single Source of Truth Enum Contract)
- 数据库字段的物理取值与业务含义必须唯一注册于 `domains/hsa/configs/schema_registry.yaml`。
- 性别字段规范：
  - 表：`fqz_fymx_test.gend`
  - 枚举：`'1'` 代表男性（注意物理可能存在尾部制表符，推荐使用 `LIKE '1%'`），`'2'` 代表女性（推荐使用 `LIKE '2%'`）。
  - 严禁在 Prompt 提示词中随意猜测枚举，一律由 `AdaptiveSelector` 从 Schema Registry 动态装载。

### 2.5 神经符号门禁 (Neuro-Symbolic Gate)
- **定义**：将大语言模型的概率生成（Neuro / System 1）与确定性抽象语法树解析、布尔代数推导、类型系统（Symbolic / System 2）深度耦合的防御机制。
- **定位**：杜绝单纯依赖 Prompt 堆叠或 LLM-as-a-Judge 导致的不稳定性和同频幻觉，确保业务关键约束具备数学可证明的 100% 拦截率。
- **详见工程指南**：[neuro_symbolic_guardrails_and_agent_engineering_guide.md](neuro_symbolic_guardrails_and_agent_engineering_guide.md)

### 2.6 客观度量与报告对账 (Objective Metric Evaluation & Reporter Alignment)
- **定义**：在智能体输出最终审计报告前，通过纯代码与正则/数据解析（如 `AuditMetricEvaluator.extract_totals`）直接对底层数据库返回的结构化行记录进行精确汇总（总违规条数、总涉案金额）。
- **原则**：严禁放任大模型在最终报告撰写阶段自由估计或主观改写统计数值；报告前置注入由物理执行结果直接算得的客观真值，彻底杜绝报告端的统计幻觉。

### 2.7 经验库防投毒门禁 (Experience Anti-Poisoning Gate)
- **定义**：基于 Hello-Agents 的 Anti-Error-Replay 原则，在语义经验库（`ExperienceManager`）持久化（`save_audit_experience`）前设立符号硬拦截。
- **原则**：任何尝试作为 Golden Example 沉淀进向量数据库的 SQL，必须先通过 AST 静态矛盾检测器。凡包含恒假逻辑、标量互斥或非法区间的代码一律拒绝入库，切断脏经验在未来相似问题检索中自我强化与污染的恶性循环。

### 2.8 单行伪排除反模式 (Single-Row Pseudo-Exclusion Anti-pattern)
- **定义**：在伴随依赖缺失核查（如无手术收取麻醉费）中，模型错误地在单条明细记录的 WHERE 子句中直接施加否定过滤（如 `WHERE hilist_name LIKE '%麻醉%' AND hilist_name NOT LIKE '%手术%'`）。
- **危害**：由于费用明细表中每行记录仅代表单一项目，任何麻醉记录本身都不会包含“手术”字符，导致所有正常的麻醉明细都被误判为违规，造成 100% 假阳性雪崩。
- **治理铁律**：由 `ContradictionDetector._check_archetype_antipatterns()`（经 Gate 2 `QualityGate.validate_sql_semantics` 调用）进行语法结构拦截，强制要求在就诊结算粒度使用跨行关联（`NOT IN (SELECT ...)`、`LEFT JOIN ... IS NULL`）或窗口聚合进行对撞。

### 2.9 手术分解与套收计费联合核验铁律 (Split Billing Joint Verification)
- **定义**：在手术分解收费、套收与拆单计费（如主干手术与子步骤拆分计费）中，违规行为发生在同一就诊/结算流水（`setl_id` 或 `mdtrt_id`）内同时计收了主干项目与其包含的附带项目。
- **反模式**：模型错误地在单行明细记录的 WHERE 子句中同时施加不同项目的匹配（如 `WHERE hilist_name LIKE '%切除%' AND hilist_name LIKE '%引流%'`），因单条记录不可能同时为两项手术而导致恒假 0 行。
- **治理铁律**：由 `ContradictionDetector._check_archetype_antipatterns()`（经 Gate 2 `QualityGate.validate_sql_semantics` 调用）进行结构拦截，强制要求在同一就诊粒度通过自连接 JOIN、子查询或 `GROUP BY setl_id` 统计项目种类（`HAVING count(DISTINCT hilist_name) > 1`）进行联合比对。

### 2.10 药贩子跨机构网络与异常购药聚合铁律 (Drug Resale Network Aggregation)
- **定义**：针对倒药闭环、套现与门诊慢特病高频超量购药，违规特征在于参保人在短时间内高频次跨机构购药，其单次开药剂量通常处于正常范围。
- **反模式**：模型错误地在单条明细流水上施加 `WHERE cnt > 100`（导致漏检）或直接对流水施加 `LIMIT` 采样（导致截断）。
- **治理铁律**：由 `ArchetypeRegistry` 强制声明 `requires_group_by=True` 与 `forbid_raw_limit=True`，强制要求按参保人维度（`GROUP BY psn_no` 或 `psn_no, toDate(setl_time)`）聚合统计就诊频次、总额或定点医药机构数门限。

### 2.11 数理等值与上下界区间形式化相容铁律 (Equality-Range Formal Consistency)
- **定义**：任何属性如果被同时赋予标量等值（`col = V`）与数值/时间上下界（`col > L` 或 `col < U`），或被施加允许集合与排除集合（`col IN (...) AND col NOT IN (...)`），必须满足形式化代数相容性。
- **治理铁律**：由 `ContradictionDetector` 执行静态 AST 数理判定，当等值违反下界/上界，或 IN 允许列表被 NOT IN 完全排除时，在物理执行前执行 100% 形式化拦截，杜绝暗中返回空集导致的推理中毒。

### 2.12 领域原型深度收敛与场景外围深模块化 (Archetype Locality & Deep Module Consolidation)
- **定义**：遵循 Matt Pocock 深模块原则（Codebase Design），消除霰弹式修改（Shotgun Surgery）。所有审计任务原型（`AuditArchetype`）、目标表映射、强约束提示统一由 `ArchetypeRegistry` 作为单一事实源收敛。
- **架构接缝与高杠杆**：
  - `SceneTableSelector` 内部深度融合 `ArchetypeRegistry`，其接缝方法 `get_enforcement_hint(query)` 在提供底层物理表 schema 指引的同时，自动注入任务原型的结构不变式（如伴随缺失子查询要求、手术分解自连接要求、药贩子参保人聚合要求），调用端（`AuditCoderAgent`, `ContextBuilder`）一次调用即可获得极高杠杆保护。
  - `QueryClassifier` 与 `QualityGate` 统一通过 `ArchetypeRegistry` 获取领域原型范畴，彻底摒弃调用端散落的浅层硬编码关键词列表。

### 2.13 出口门禁 (Egress Gate / Single Outbound Boundary)
- **定义**：所有发往客户端的内容只经 `app/api/egress` 一处放行与渲染。协调器只做「来源 → 级别」定级并产出 `OutboundItem`；是否可见、如何编码一律由 `EgressGate` 依据 `policy.py` 的单一策略表决定。
- **内容级别**：`ANSWER` 交付正文、`PROGRESS` 阶段状态、`TITLE` 会话标题、`CONTROL` 流控信令对普通用户可见；`REASONING` 思维链、`NODE_INTERMEDIATE` 中间节点文本、`TOOL_IO` 工具出入参与 SQL、`TELEMETRY` 算力遥测、`DIAGNOSTIC` 引擎型号与原始异常仅管理员可见（普通用户只收阶段状态与最终报告）。
- **受众确认**：管理员只来自服务端令牌（`ARGUS_ADMIN_TOKEN`，`hmac.compare_digest` 比对）或本机直连（回环地址且无代理转发头），其余一律普通用户；客户端自报的角色头不是任何判据。
- **整文门禁**：交付正文原文缓冲、在完整文本上过滤（报告结构标记 `[[[AUDIT_REPORT_V2]]]` / `[[[END_REPORT]]]` 原样保留 + 协议标签剥离 + 标识符 / SQL 掩码 + 库表元语句剔除 + 残留自检），只删内容不重排版面（Markdown 换行流保持原样），按交付域选择档位（审计域最严，法律域仅剥离协议标签）；确需流式放行时用有状态 `StreamTextGuard` 在安全切点上过滤。
- **非流式出口**：历史、会话标题、话题整理等 JSON 接口里的 LLM 生成文本经 `filter_answer_text` / `history_messages_for_client` 过滤，与流式出口同一档位；存量历史在读取时兜底（过滤幂等）。
- **默认拒绝**：未登记的事件类型、节点、带内标签、API 路由一律按内部内容处理（未登记路由归运维面，非管理员 403）；新增出口 / 事件 / 节点 / 路由而不登记，`tests/unit/egress` 守卫测试直接失败。
- **反模式**：
  - 逐出口正则补丁：每个 `yield` 点各自 `sanitize`，新增出口必然漏网。
  - 请求头开关：以 `X-User-Role` 之类的客户端自报头决定特权。
  - 前端折叠隐藏：内部内容照常下发，只靠界面折叠。
  - 片段脱敏：对被切点拆开的流式片段逐片过滤（标识符拆成 `med_` + `type` 后两段都不命中，拼起来即原文）。
  - 原文落盘：历史持久化取模型原文而非门禁放行后的交付正文，历史接口成为旁路。
