# SPEC-221: 确定性缓存自愈、查询端窄投影与实体 Schema 映射规约
## (Deterministic Cache Invalidation, Query-Time Projection, and Entity Schema Grounding)

- **状态**: 已落地（核心机制已实现）
- **现行代码映射**: `ActionCacheManager.get_or_compute(question, fingerprint=None, validator=None, computer=None)`（`app/core/memory/action_cache.py`）、`SceneTableSelector` + `SchemaRegistry`（`app/core/scene_table_selector.py`、`app/core/schemas.py`）、`ToolEvidenceExtractor`（`app/core/tool_engine/tool_evidence_extractor.py`）、`SchemaGrounder`（`app/core/tool_engine/grounder.py`）与 `SQLSecurityGatewayProtocol`（`domains/hsa/skills/sql/sql_security_gateway.py`）。
- **参考架构**: Matt Pocock Deep Modules Philosophy & Hello-Agents Context Governance
- **相关领域术语**: [CONTEXT.md](file:///f:/chain/argus-agent/CONTEXT.md)

---

## Problem Statement

医保基金审计智能体在复杂场景盲测与生产对账中暴露出三个根本性的架构缺陷，直接导致审计召回率严重偏低、公文报告虚假合规以及底层执行崩溃：

1. **历史脏缓存缺乏内容感知与自愈能力**：
   系统目前的动作缓存层仅基于输入文本的弱相似度匹配历史执行结果。当开发者清洗了提示词中的投毒指令（如移除 `LIMIT 1000`）或更新了审计逻辑后，系统依然盲目命中包含历史旧缺陷的废弃 SQL，导致提示词修改完全失效；全盘禁用缓存又会导致高频任务失去毫秒级加速。用户需要的是：**当系统有新内容演进时，能够自动感知并更新缓存，而非死板调用脏缓存**。

2. **结果集缺乏 Token 经济学约束与暴力截断导致的崩溃**：
   SQL 查询端在编写时未根据任务意图考量返回尺寸与字段宽度，在全量普查场景中全量拉取数千条明细宽表记录，导致内存字符串瞬间膨胀至十余万字符。下游保护机制在固定字符数处生硬切断字符串，破坏了 JSON 结构完整性（报 `unterminated string literal`），下游报告解析器因语法崩溃回退为 0 条记录和 ¥0.00，制造了严重的虚假合规。

3. **大模型生成虚构中文表名与安全层打补丁工程**：
   系统在向大模型输入上下文时，未将用户自然语言中的业务专有名词（如“调取全市医药机构资质名录库”）与底层物理表进行前置确定性绑定。大模型作为概率续写引擎，直接将自然语言直译为 SQL 表名（`FROM 医药机构资质名录库`）。开发人员在安全网关中通过硬编码几十个中文别名进行字符串替换，属于典型的泄露抽象与补丁工程，掩盖了真实问题。

---

## Solution

遵循 Matt Pocock 的“深模块（Deep Modules）”、“确定性接缝（Deterministic Seams）”与“消除不可能状态（Make Impossible States Unrepresentable）”原则，构建自愈、精益与确定性的审计执行底座：

1. **缓存自愈体系（Fingerprint Hashing & Cache Contract Assertion）**：
   - 引入确定性环境指纹：将缓存项强绑定至由“提示词版本指纹 + 物理 Schema 版本指纹 + 任务原型标识”组成的复合指纹哈希。
   - 实施读取时契约断言：当检索到候选缓存条目时，深模块在将其暴露给上游前必须执行静态语义契约审查（如全量任务严禁带 LIMIT、表名必须存在）。若契约不符，判定为缓存腐蚀，系统物理清除该脏条目，触发大模型重新生成并回写最新结果。

2. **查询端按需窄投影与数据库内聚合（Query-Time Narrow Projection & DB-Side Aggregation）**：
   - 将计算逻辑彻底留在 ClickHouse 数据库内部：全量普查与宏观对账任务强制生成标量聚合查询（返回总人次、总涉案金额、典型样品列表），返回数据量从 10 万字符压缩至百字节以内。
   - 举证任务实施最小必须字段投影（Narrow Projection），废除宽表冗余列，并在 SQL 端显式限制前 N 条典型案卷。
   - 彻底废除字符串暴力切片，在数据容器层实施合法的结构化对象切片，保证数据始终处于语法自洽的合法状态。

3. **确定性业务实体到物理 Schema 映射（Deterministic Entity-to-Schema Grounding）**：
   - 在输入进入大模型之前，通过单一事实源注册中心建立显式的业务实体字典映射，将自然语言概念严格锚定到物理表与物理列。
   - 拔除安全层中硬编码的二十余处中文别名补丁，让安全哨兵回归其纯粹的静态语法防御职责。

---

## User Stories

1. As an 医保基金稽核员, I want 系统在核查“定点医药机构资质名录”时自动命中真实的物理名录底表, so that 我能够统计出全市全部 587 家纳管机构而非因表名报错得到 0 家。
2. As an 医保基金稽核员, I want 系统在全量排查“男性结算妇科药品”时能够返回全部 4,613 条真实涉案事实, so that 审计结果不会因为人为编写的 `LIMIT 1000` 而遗漏数千条涉案数据。
3. As an 医保风控专家, I want 系统在核查宏观普查类任务时直接在数据库端计算总金额与违规条数, so that 系统不需要将几千条明细全部拉入大模型上下文，避免 Token 巨量消耗与时延激增。
4. As an 医保风控专家, I want 系统在举证具体案卷时只返回涉案人员编号、药品名称与涉案金额等必要字段, so that 报告中呈现高信号密度的证据链，排除无关宽表字段干扰。
5. As an 审计系统开发者, I want 在修改了系统提示词或规则配置后，历史缓存中的旧 SQL 自动失效, so that 我的规则修复能够立即生效，而不会被本地持久化的旧 SQL 覆盖。
6. As an 审计系统开发者, I want 缓存命中时自动校验该 SQL 是否符合当前任务的不变式契约, so that 哪怕历史存留了带 `LIMIT` 的 SQL，也能被自动识别并清理重写，实现自愈。
7. As an 系统运维工程师, I want 结果集在应用层流转时始终保持为合法的结构化对象, so that 永远不会因为字符串字符切断引发 `unterminated string literal` 导致服务假死或回退报错。
8. As an 质量审计工程师, I want 安全哨兵严格拒绝任何不存在的中文表名, so that 倒逼上游意图规划与 Schema 解析模块尽职完成确定性映射，杜绝系统出现脏数据补丁。
9. As an 基准测试评估员, I want 盲测套件在运行前能够感知代码与配置变更并自动刷新基线, so that 评估大盘反映的是智能体当前的真实智能水平而非陈旧的缓存。
10. As an 医保监督长官, I want 审计报告在底层数据库发生语法或物理故障时直接亮起红灯并暴露断面, so that 系统绝对不会在没执行 SQL 的情况下撒谎报告“系统高度合规、0条异常”。

---

## Implementation Decisions

### 1. 架构模块划分与职责下沉 (Deep Module Decoupling)

- **缓存自愈深模块 (ActionCacheManager)**：
  - 将缓存实现收敛于单一窄接口：`get_or_compute(query, context_fingerprint, validator, computer)`。
  - 缓存项内部存储结构扩展：除原始 SQL 与方法论外，必须持久化 `prompt_version`、`schema_hash` 与 `archetype_tag`。
  - 读取判定逻辑：
    1. 比较指纹：若当前系统的 Prompt/Schema 指纹与条目记录不匹配，直接失效；
    2. 执行校验器：将缓存 SQL 送入传入的 `validator`。若发现 `LIMIT` 存在且当前任务为全量统计，立即判定不合规；
    3. 自愈动作：将失效条目从底层持久化文件中物理移除，转由 `computer` 调用模型重新生成，并用最新契约写回。

- **确定性实体映射深模块 (PhysicalSchemaRegistry)**：
  - 建立单一事实源业务实体字典（`BusinessEntityMapping`），建立自然语言业务术语（如“医药机构资质名录库”、“医保行政区划代码字典表”、“费用明细流水”）到物理表（`fqz_all_yy_yd`, `fqz_admdvs`, `fqz_fymx_test`）的完全映射。
  - 在生成模型输入载荷时，强制将该映射渲染于事实分区顶端，显式禁止使用对应的自然语言中文名作为 SQL 表名。

- **SQL 投影与 Token 经济学规范 (SQL Projection Policies)**：
  - 将审计任务严格区分两种执行形态：
    - **形态 A (Macro Metric Census / Aggregation)**：用户问题包含“统计...总数/总金额/分布/层级”等宏观普查意图。此时模型被硬性注入规范：只允许生成聚合度量 SQL（`count(*)`, `sum(...)`, `groupUniqArray(...)`），严禁使用明细 SELECT。
    - **形态 B (Specific Case Sampling / Detail Probe)**：用户问题要求“列出涉案明细/提供典型案卷”。此时模型仅投影业务主键与审计金额列，严禁 `SELECT *`，并必须在 SQL 端显式附带 `LIMIT 20` 样本控制。
  - 数据提取器（EvidenceExtractor）彻底废除 `[:12000]` 的字符串字符切片，改用内存中对 `List[dict]` 的元素截取（如 `rows[:20]`），随后通过紧凑 JSON 序列化注入上下文，保证 JSON 结构 100% 语法自洽。

- **安全防御哨兵回归本职 (SQLGuardian Stripping)**：
  - 彻底剔除 `SQLGuardian` 中充当垃圾收集器的二十余项表名硬编码字符串替换（`_name_mappings`）。
  - 若 SQL 中依然存在非物理白名单表名，安全哨兵执行纯粹的拒绝与打回重写，坚守 Fail-Fast 原则。

---

## Testing Decisions

### 1. 测试原则与最佳实践
- **严禁测试实现细节**：测试只针对模块的对外契约输入与输出行为，不依赖内部私有变量或私有函数。
- **不可妥协的红绿灯机制 (Red-Green Verification)**：在修复前必须先编写能够精确复现问题的红灯测试；代码实现完成后见证由红变绿。

### 2. 核心测试接缝 (Testing Seams)

1. **缓存自愈契约测试接缝 (`tests/unit/test_action_cache_self_healing.py`)**：
   - *测试场景 1（指纹变更触发失效）*：预置一条旧指纹缓存，当传入更新后的 Prompt 版本指纹时，断言缓存未命中并触发了新内容生成，且新内容成功覆盖旧缓存。
   - *测试场景 2（全量任务违禁 LIMIT 自动淘汰）*：预置一条包含 `LIMIT 1000` 的历史缓存，当以全量普查（Census）意图检索时，断言校验器拒绝该条目，条目从缓存存储中物理清除。

2. **查询投影与结构化保护接缝 (`tests/unit/test_query_projection_and_evidence.py`)**：
   - *测试场景 1（聚合查询低 Token 契约）*：模拟全量普查意图，断言生成的 SQL 顶层节点为聚合函数（`count/sum`），返回数据行数为标量（1 行）。
   - *测试场景 2（防字符串切断损坏）*：传入包含数千条合法字典的巨大结果集，断言提取器输出始终是可以通过 `json.loads` 解析的合法 JSON 对象，严禁抛出 `unterminated string literal`。

3. **实体 Schema 映射契约测试接缝 (`tests/unit/test_entity_schema_grounding.py`)**：
   - *测试场景 1（医药机构名录实体锚定）*：输入包含“调取全市医药机构资质名录库”，断言生成的 Schema 事实载荷中明确指明物理主表为 `fqz_all_yy_yd` 并附带禁止自然语言表名的警示。
   - *测试场景 2（行政区划字典实体锚定）*：输入包含“全国医保标准行政区划代码字典表”，断言主表确定性解析为 `fqz_admdvs` 且物理字段包含 `admdvs`。

---

## Out of Scope

1. 数据库物理 DDL 的结构修改（ClickHouse 底表字段与类型保持静态现状，不修改底层列）。
2. 图数据库 Neo4j 的物理部署与复杂图时序算子（专注于 ClickHouse 主线审计与 LLM 管道）。
3. 外部第三方前端 UI 界面的重构。

---

## Further Notes

本规约作为后续 TDD 单元测试与代码重构的单一权威依据。实施时应严格按照：
`编写红灯测试 -> 验证红灯失败 -> 编写最小深模块实现 -> 见证测试全绿 -> 真实用例端到端对账`
的标准化闭环推进，杜绝任何未经测试验证的随意补丁代码。
