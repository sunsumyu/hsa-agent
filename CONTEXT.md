# Argus-Agent — 领域词汇表

面向医保基金智能审计多智能体系统的领域语言与反模式边界。

## Language

### 核心审计概念

**审计主体（Audit Subject）**:
医保违规行为的承受载体或筛选目标人群/机构/单据，必须作为正向约束进入 `WHERE` 子句（如男性使用妇科项目时主体为 `gend LIKE '1%'`）。
_Avoid_: TargetObject、将客体否定条件泛化到主体

**违规客体（Violation Feature）**:
审计主体所发生或接受的非合规医疗服务、药品、耗材、负数退费流水或时间重叠行为。
_Avoid_: SubjectFilter、审计对象

**审计原型（Audit Archetype）**:
医保审计任务的七类标准结构分类（互斥排他、时序重叠、频次离群、伴随依赖缺失、负数冲正退费、零发现基线合规、目录字典核查），统一收敛于 `ArchetypeRegistry`。
_Avoid_: 散落在各调用端的硬编码关键词列表

### 防腐与校验概念

**认知解耦（Cognitive Decoupling）**:
将推理切分为“意图规划（锁定主体/客体/原型）”与“ClickHouse 语法合成”两个独立阶段的范式。
_Avoid_: 单步自由拼 SQL

**神经符号门禁（Neuro-Symbolic Gate）**:
用 `sqlglot` AST 解析、布尔代数推导与类型系统对大模型概率输出进行确定性拦截的防御层。
_Avoid_: 仅靠 Prompt 自律或单次 LLM-as-a-Judge 兜底

**恒假互斥谓词（Contradiction Predicate）**:
同一作用域内交集为空的布尔矛盾条件（二元全排除、等值冲突、正反否定、空值矛盾、IN 冲突、区间倒置）。

**单行伪排除反模式（Single-Row Pseudo-Exclusion）**:
在伴随依赖缺失核查中误对单条明细同时做排除过滤（如既含“麻醉”又不含“手术”），必须在结算粒度用跨行关联或 `NOT EXISTS` 对撞。

**手术分解联合核验（Split Billing）**:
在同一就诊/结算流水（`setl_id` / `mdtrt_id`）粒度通过自连接或分组计数比对主干手术与拆分子项是否同时计收。

**药贩子跨机构聚合（Drug Resale Network）**:
在参保人维度（`GROUP BY psn_no`）聚合并核查高频跨机构购药与总额门限，禁止对原始明细加 `LIMIT` 截断。

**确定性对账（Deterministic Reconciliation）**:
最终违规笔数与涉案金额由代码直接核算底层结构化结果行（剥离汇总尾行），不交由大模型估算。
_Avoid_: LLM 摘要估算统计数

**经验库防投毒门禁（Anti-Poisoning Gate）**:
任何样本 SQL 沉淀进向量经验库前必须通过静态矛盾检测器，阻断脏经验被未来检索自强化。

**单一事实源枚举契约（Enum Contract）**:
数据库字段物理取值唯一注册于 `configs/schema_registry.yaml`（如性别值尾部可能含制表符，优先使用前缀匹配 `LIKE '1%'`）。
_Avoid_: 在 Prompt 中凭记忆猜测枚举值

## Related Records

- 原 §2 认知解耦、AST 拦截与六类反模式细则见 [`docs/guardrails_and_antipatterns.md`](docs/guardrails_and_antipatterns.md)。
- 神经符号防御工程指南见 [`docs/neuro_symbolic_guardrails_and_agent_engineering_guide.md`](docs/neuro_symbolic_guardrails_and_agent_engineering_guide.md)。
