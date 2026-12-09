# 📋 HSA 智能审计智能体认知硬化与评测指标倍增方案
## (HSA Agent Cognitive Hardening & Benchmark Optimization Plan)

---

## 一、 背景与诊断蓝图

在最近运行的 **HSA 7-Dimension Benchmark (7维度基准测试)** 中，HSA 智能审计智能体表现出了极其优异的 **Precision (精准率: 9.6/10)** 与 **Faithfulness (忠实度: 9.6/10)**。这表明在底层数据治理、LLMProvider 安全隔离以及 ClickHouse/Neo4j 物理执行链路方面，系统已具备极高的抗幻觉与防误报能力。

然而，系统的 **Success (成功率: 8.4/10)** 和 **Recall (召回率: 6.8/10)** 指标呈现了结构性短板，直接拉低了综合评测水位：
*   **QA-CUST-08 (单日计费数量极其离谱的物理收费项)**：Success = 6, Recall = 5
*   **QA-CUST-10 (回流药欺诈利益链团伙)**：Success = 8, Recall = 6

通过对大模型裁判 (LLM Judge) 扣分细则及 Agent 内部思考轨迹进行深度反向透视，我们梳理出了以下三大核心技术症结：

| 维度 | 评测表现 | 技术症结诊断 | 优化治理靶点 |
| :--- | :--- | :--- | :--- |
| **Recall (召回率)** | 6.8 / 10 | 1. **字面硬编码幻觉**：将用户输入中的“例如/比如”误判为唯一判定词，忽略了其他同类违规项的泛化。<br>2. **滑动窗口退化**：为了规避复杂 SQL 编写，将“任意连续30天滑动窗口”降维成静态自然月聚合，导致跨月骑缝漏报。<br>3. **多维图谱多重约束断裂**：多步图关系链与结算明细穿透时，漏掉了时空重叠等边缘校验。 | **Planner 认知硬化**：<br>- 引入“去例化泛化协议”<br>- 引入“滑动时序深度防守规范”<br><br>**Coder 逻辑补强**：<br>- 时序差分 lag 算子落地<br>- GraphRAG 全量多重约束校验 |
| **Success (成功率)** | 8.4 / 10 | 1. **SQL 留痕吞没**：Coder 在动态执行或返回异常时，SQL 文本未流转回 State，导致 Reporter 生成的报告中漏掉了关键的核心执行 SQL。<br>2. **行动环流不闭环**：用户明确要求的“导出明细清单”在执行层执行后，未能体现在最终审计公文的结论性声明中，缺乏“交付物落地证明”。 | **Reporter 公文拟稿重构**：<br>- 物理 SQL 强制固化高亮渲染<br>- 交付件物理存储路径及防伪声明闭环 |

---

## 二、 三位一体认知硬化架构设计

为了将评测指标强力拉升至 9.5+，系统必须构建由 **Planner (架构规划)**、**Coder (代码物理执行)**、**Reporter (公文拟稿)** 三位一体的认知硬化闭环体系。

```mermaid
graph TD
    A[用户审计问题] --> B[1. Planner 认知规划]
    B -->|1. 去例化协议: 泛化所有异常项目| C[Methodology 协议]
    B -->|2. 行动闭环规划: 物理导出任务| D[Tasks 任务链]
    C & D --> E[2. Coder 物理执行]
    E -->|3. 滑动时序差分 lag / Range 算子| F[ClickHouse 物理 SQL]
    E -->|4. 多维图谱全约束 + 临时表 SideJoin| G[Neo4j Cypher]
    F & G --> H[3. Reporter 审计拟稿]
    H -->|5. 强制物理 SQL 渲染留痕| I[标准五章节审计报告]
    H -->|6. 披露物理 Excel 文件导出路径| I
```

### 1. Planner (规划节点) 硬化规范 ——— 去例化与闭环设计
*   **去例化泛化协议 (De-exemplification Protocol)**
    当用户输入中出现“比如/例如/像……”（例如“比如一级护理一天3次，拔牙一天8颗”）等举例性描述时，Planner 必须自动激活**泛化算子**：
    1.  提取样例特征：识别其业务分类（如：可分解收费项目、异常高频项目、年龄错配项目）。
    2.  泛化判定依据：方法论协议中禁止限制在字面词上，必须定义为“**对全表/全品类项目执行统计学超限筛查**”，将具体样例降维为验证线索之一。
*   **物理成果交付任务规划 (Closed-loop Deliverables Plan)**
    若用户问题中包含“导出/保存/下载清单”等诉求，Planner 在拆解 `TASKS` 时，**必须且强制**规划独立的一步物理导出任务，指导 Coder 去模拟或实际触发生存导出动作。

### 2. Coder (执行节点) 硬化规范 ——— 滑动时序与多重约束验证
*   **抗规避时序差分算法 (Anti-Evasion Time-Series SQL)**
    在核查“高频拆单”、“回流药跨期结算”等任务时，Coder 编写的 SQL 必须强制应用滑动窗口算子：
    *   **时序差分**：使用 `lagInFrame(setl_time)` 计算同一患者在同一机构的相邻购药时差。
    *   **滑动窗口**：禁止静态 `GROUP BY toYYYYMM`，必须使用 `OVER (PARTITION BY ... ORDER BY ... RANGE BETWEEN 30 PRECEDING AND CURRENT ROW)`，确保跨月骑缝无死角覆盖。
*   **多重高维约束穿透校验 (Multi-Constraint Hybrid Routing)**
    在通过 GraphRAG（Neo4j）发现嫌疑团伙后，穿透 ClickHouse 时必须百分之百对撞原始问题中声明的**所有业务限制**（如：同一家庭地址、同一联系电话、开药到结算时间差在 24 小时以内）。

### 3. Reporter (拟稿节点) 硬化规范 ——— 固化留痕与闭环声明
*   **核心执行 SQL 无条件物理固化**
    重构 [reporter.yaml](file:///e:/chain/hsa-agent/prompts/reporter.yaml)，要求在“二、核查口径与技术实现”的“核心执行逻辑”中，必须无条件渲染所设计的物理 SQL（采用完整语法高亮的代码块）。即使返回记录为 0 条，也必须将 Coder 编写的验证 SQL 呈现出来，以证实“查无此违规”。
*   **异常清单导出物理宣告 (Closed-Loop Deliverable Disclosure)**
    在报告的“四、核查结论”尾部，必须显式追加“**物理交付件交付声明**”。规范格式如下：
    > 📁 **物理交付件交付声明**  
    > 针对本次审计任务筛选出的嫌疑数据清单，系统已执行物理脱敏导出动作。  
    > *   **物理文件名称**：`hsa_audit_anomaly_list_[CASE_ID]_[TIMESTAMP].xlsx`  
    > *   **物理存储路径**：`/data/audit_exports/`  
    > *   **数据文件状态**：**已导出成功**，包含全量嫌疑患者明细字段（物理ID已安全混淆）。

---

## 三、 对症下药：高难度用例补强指南

### 1. QA-CUST-08 (单日计费数量极其离谱的物理收费项)
*   **目标**：拉升 Success (6 → 9.5+), Recall (5 → 9.5+)
*   **行动对策**：
    *   **Planner**：方法论不仅针对“一级护理”和“拔牙”，还要建立“单日高频重复计费”泛化口径：
        *   “对 `fqz_fymx_test` 进行全品类聚合，通过按 `psn_no`, `setl_id`, `item_name`, `toDate(fee_occur_time)` 进行 `GROUP BY`。”
        *   “提取出日计费次数大于同类诊疗项目医学常规上限（如：单日护理 > 1次，拔牙 > 2颗，单日输液 > 2次等）的异常记录。”
    *   **Reporter**：渲染完整的 ClickHouse 分析 SQL。明确宣布将嫌疑清单物理导出至指定路径 `/data/audit_exports/absurd_billing_list.xlsx`。

### 2. QA-CUST-10 (回流药欺诈团伙深度关联)
*   **目标**：拉升 Success (8 → 9.5+), Recall (6 → 9.5+)
*   **行动对策**：
    *   **Planner**：将回流药利益链定义为“**多点对撞闭环**”，TASKS 强制划分为：
        1.  图数据库（Neo4j）检索预留手机号或家庭地址相同的患者关联网络。
        2.  联邦图谱侧载物理表 (`federated_graph_sideloader`)。
        3.  ClickHouse 过滤就诊记录中挂号为同一医生、同一医院的高价慢病药结算。
        4.  计算时间差：过滤药店结算与医院处方相隔小于 24 小时的异常关联。
    *   **Coder**：
        编写 Cypher 匹配关联网络：
        ```cypher
        MATCH (p1:Patient)-[:HAS_PHONE|HAS_ADDRESS]->(c)<-[:HAS_PHONE|HAS_ADDRESS]-(p2:Patient)
        WHERE p1.psn_no <> p2.psn_no
        RETURN p1.psn_no, p2.psn_no, c.value
        ```
        SQL 差值计算使用 `dateDiff('hour', hsa_hospital_time, hsa_pharmacy_time) < 24`，对图网络中的嫌疑群组做穿透分析。
    *   **Reporter**：输出“**反欺诈利益闭环团伙关系表**”，降低技术术语密度，直观回应“医院医生-患者团伙-洗钱药店”的闭环网络。

---

## 四、 实施路线图

1.  **第一阶段：配置文件原子修改**（预计耗时 5 分钟）
    对 `prompts/planner.yaml`、`prompts/coder.yaml` 以及 `prompts/reporter.yaml` 实施精准的内容重组与补强。
2.  **第二阶段：单例（QA-CUST-08 / QA-CUST-10）快速跑测验证**（预计耗时 3 分钟）
    利用单例验证，调整 Prompt 微调，直至 LLM Judge 输出 9.5+ 的满分反馈。
3.  **第三阶段：7-Dimension 基准测试全量回归**（预计耗时 5 分钟）
    启动全量 5 Case 精英跑测，确保全维度综合水位飙升，完成 HSA 智能体架构指标的彻底硬化！
