# Argus-Agent — 领域词汇表

面向医保基金智能审计系统的统一业务语言与审查口径。

## Language

**审计主体（Audit Subject）**:
医保违规行为的发生载体，即规则所要筛查的目标参保人群、医疗机构或就诊单据。
_Avoid_: TargetObject、受检客体

**违规客体（Violation Feature）**:
审计主体接受或发生的非合规医疗服务、药品、耗材、负数退费流水或异常时序行为。
_Avoid_: SubjectFilter、审计主体

**审计原型（Audit Archetype）**:
医保违规排查的通用业务模式（`ArchetypeCategory` 定义 11 类范畴，`audit_archetypes.yaml` 注册 10 个原型，涵盖对账汇总、盘点、排名、互斥排他、临床目录、伴随依赖缺失、时序重叠、负数冲正退费、分解收费、倒药网络与综合审计）。
_Avoid_: 查询模板、规则标签

**伴随依赖缺失（Missing Companion）**:
某诊疗项目的计费必须以另一前提项目或检查记录同时存在为依据，缺失该前提即构成违规。
_Avoid_: 单项缺失、孤立违规

**分解收费（Split Billing）**:
在同一就诊或结算周期内，将本应合并计价的主干诊疗或手术拆分为主项与附带子项重复收取费用。
_Avoid_: 拆单、单项重复

**异常购药网络（Drug Resale Network）**:
参保人在短期内高频跨多家定点医药机构购取超出合理消耗量的药品，单次处方量往往正常但跨机构累计显著离群。
_Avoid_: 大额开药、超量单方

**零发现基线（Zero-Findings Baseline）**:
当合规排查在真实数据中返回零条违规线索时，代表该规则下业务合规的客观事实，而非系统故障。
_Avoid_: 空结果异常、查询失败

**确定性对账（Deterministic Reconciliation）**:
在生成最终审计结论前，直接由程序对底层明细结果核算总违规笔数与总涉案金额，确保报告统计与证据完全一致。
_Avoid_: 模型摘要估算、近似汇总

**神经符号门禁（Neuro-Symbolic Gate）**:
将大模型的概率语义生成与确定性形式化规则校验结合的双层防御机制，用于拦截逻辑矛盾与语法风险。
_Avoid_: 纯提示词约束、软校验

**经验防投毒（Anti-Poisoning）**:
在将历史审计样本沉淀为可复用范例前执行形式化合法性校验，防止错误逻辑进入经验记忆造成自我强化污染。
_Avoid_: 经验直存、自动回放

**出口门禁（Egress Gate）**:
所有发往客户端内容的唯一出口：按受众与内容级别放行、对交付正文做整文门禁，并渲染强类型 SSE / 带内暗号 / 法律 JSON 三种传输形态；未登记的内容默认不出系统。
_Avoid_: 各出口自行过滤、前端折叠隐藏、默认放行

**内容级别（Content Class）**:
按来源（事件类型 + 节点角色）而非文本内容确定的出站级别。交付正文、阶段状态、会话标题、流控信令对普通用户可见；思维链、中间节点文本、工具出入参、算力遥测、诊断信息仅管理员可见。
_Avoid_: 敏感词过滤、内容嗅探、按文本猜级别

**受众（Audience）**:
由服务端确认的请求方身份（普通用户 / 管理员），只来自管理员令牌或本机直连，是出站特权的唯一依据。
_Avoid_: 角色请求头、客户端自报身份

**交付正文（Delivered Answer）**:
经出口门禁整文过滤后实际下发的回答文本，历史持久化只认它；思维链与管理员专属内容永不计入。
_Avoid_: 模型原文落盘、思维链入库、片段脱敏

## Related Records

- 主客体 SQL 语法约束、物理字段规则与静态 AST 防腐细则见 [`docs/guardrails_and_antipatterns.md`](docs/guardrails_and_antipatterns.md)。
- 神经符号防御工程指南见 [`docs/neuro_symbolic_guardrails_and_agent_engineering_guide.md`](docs/neuro_symbolic_guardrails_and_agent_engineering_guide.md)。
