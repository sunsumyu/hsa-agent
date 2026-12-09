# HSA-Agent 语义漏斗（Semantic Funnel）泛化架构设计

> 本文档详细阐述了 HSA-Agent 如何通过"非结构化业务口语"到"高精度物理库指令"的动态语义漏斗映射管线，彻底终结"硬编码规则穷举地狱"，实现工业级审计泛化能力。

---

## 1. 核心问题：为什么需要语义漏斗？

在真实医保审计场景中，一线稽查人员的提问充满非标化词汇与口语（例如"感冒发烧花了大价钱"、"小诊所开神仙药"）。而数据库物理层是绝对精确、静态的。

如果试图在 Prompt 中穷举疾病名称同义词、或用 `if-else` 静态映射，系统很快因规则冲突与上下文暴涨而崩溃。

**语义漏斗架构**通过将解析管线拆分为四个层次，层层过滤与翻译，最终落到 100% 准确的底层物理字段上：

```
              【用户口语/非标提问】 (例如: "感冒发烧在小诊所花了大价钱")
                         │
                         ▼
┌─────────────────────────────────────────────────────────┐
│ 阶段一：意图重写与泛化 (Query Rewrite)                   │──> 大模型常识泛化分类
└─────────────────────────┬───────────────────────────────┘
                         │ (重写为：[急性上呼吸道感染...], [一级以下医疗机构...])
                         ▼
┌─────────────────────────────────────────────────────────┐
│ 阶段二：向量化术语本地检索 (Vectorized RAG)              │──> ICD-10/耗材编码相似度对齐
└─────────────────────────┬───────────────────────────────┘
                         │ (精准码：'J00.x00', 'J06.900')
                         ▼
┌─────────────────────────────────────────────────────────┐
│ 阶段三：知识图谱多跳推理 (Graph Hierarchy)               │──> 图上下位包含关联与联邦侧载
└─────────────────────────┬───────────────────────────────┘
                         │ (通过 Cypher BELONGS_TO*1..2 侧载数千家门诊编码)
                         ▼
┌─────────────────────────────────────────────────────────┐
│ 阶段四：动态基线探测 (Dynamic Baseline)                  │──> 双阶段 SQL 统计学防漏检
└─────────────────────────┬───────────────────────────────┘
                         │ (Phase 1 算出 95分位数, Phase 2 过滤违规)
                         ▼
            【ClickHouse 物理执行与证据留痕】 (高 Recall + 高 Success)
```

---

## 2. 四大核心支柱深层技术方案

### 支柱一：意图重写与业务泛化（Query Rewrite）

* **目标**：不编写 SQL，仅将"口语化大白话"翻译为标准医学概念与数据科学指标。
* **技术实现**：在 Text2SQL 之前物理拦截输入，调用具备医疗背景的轻量级大模型进行泛化重写。

**泛化输入与输出对比：**

* **口语输入**：*"把昨天那些在小诊所看感冒花了大价钱的单子找出来。"*
* **重写器 JSON 输出**：
  ```json
  {
    "rewritten_entities": {
      "hospital_levels": ["一级医院", "未定级基层医疗机构", "村卫生室", "诊所"],
      "disease_keywords": ["感冒", "上呼吸道感染", "急性咽炎", "流行性感冒"],
      "financial_metric": "medfee_sumamt",
      "statistical_cutoff": "DYNAMIC_QUANTILE_95"
    }
  }
  ```

---

### 支柱二：向量化术语字典级相似度检索（Vectorized RAG）

* **目标**：杜绝大模型在盲写 SQL 时对 ICD-10 等临床编码的臆造与幻觉。
* **技术实现**：将医保局官方发布的数十万条《ICD-10 疾病字典表》在启动前导入 FAISS 向量数据库。

**自动检索流程：**
1. 智能体识别到重写实体的关键词 `"disease_keywords": ["感冒"]`。
2. 触发 `query_medical_dictionary(query="感冒", dictionary="ICD-10")`。
3. 向量检索通过语义相似度返回最贴切的物理编码：
   * `J00.x00`（急性鼻咽炎[感冒]）
   * `J02.900`（急性咽炎）
   * `J06.900`（急性上呼吸道感染）
4. **兜底机制**：若相似度 < 0.65（冷僻词），立即触发 LLM 零样本医学推理降级，实时转译出官方 ICD-10 前缀，实现 100% 泛化。
5. 最终产生精准 SQL：`WHERE disease_code IN ('J00.x00', 'J02.900', 'J06.900')`

---

### 支柱三：知识图谱多跳推理与联邦侧载（Graph Hierarchy）

* **目标**：解决"小诊所"等包含成百上千家物理网点的上下位概念映射问题。
* **技术实现**：利用 Neo4j 建立机构与等级的层级包含关系。

**关系图谱建模：**
```
(定点诊所 A) -[:BELONGS_TO]-> (乡村卫生室) -[:BELONGS_TO]-> (基层医疗机构)
(定点诊所 B) -[:BELONGS_TO]-> (社区卫生服务中心) -[:BELONGS_TO]-> (基层医疗机构)
```

**跨库联邦侧载流程：**
```cypher
MATCH (h:Hospital)-[:BELONGS_TO*1..2]->(level {name: '基层医疗机构'})
RETURN h.fixmedins_code AS code
```
图谱引擎自动检索所有末端机构代码，触发 `federated_graph_sideloader` 动态写入 ClickHouse `Memory` 引擎临时表（如 `fqz_temp_sl_xxxx`）。

后续 SQL 直接内连接，完美避开在 SQL 里写死数千机构名称的灾难：
```sql
SELECT * FROM fqz_all_yy_yd_1 AS main
INNER JOIN fqz_temp_sl_xxxx AS temp ON main.fixmedins_code = temp.id
```

---

### 支柱四：双阶段动态统计学阈值控制（Dynamic Baseline）

* **目标**：拒绝在 SQL 中硬编码"高额"、"异常多"等阈值（如写死 `amount > 1000`），避免阈值与病种不符引起漏检。

**第一阶段：基线探测（Phase 1 SQL）**
```sql
SELECT quantile(0.95)(medfee_sumamt) AS baseline
FROM fqz_all_yy_yd_1
WHERE disease_code IN ('J00.x00', 'J06.900')
```
*执行结果：返回 `baseline = 320.50` 元（大盘 P95 均值）。*

**第二阶段：精准穿透（Phase 2 SQL）**
```sql
SELECT * FROM fqz_all_yy_yd_1
WHERE disease_code IN ('J00.x00', 'J06.900')
  AND medfee_sumamt > 320.50  -- 动态回填基线数据，实现精准穿透
```

---

## 3. LangGraph 集成实现

在 `app/agent_graph.py` 的 `PLANNER` 与 `SQLEXEC` 节点之间，物理插入全新的意图对齐节点：

```python
async def semantic_aligner_node(state: AuditState, config: RunnableConfig):
    """
    [V210.0] 前置本体意图对齐节点 (White-box Semantic Aligner)
    强制口语业务词汇到 ICD-10 及定点机构的字典与图多跳翻译。
    """
    user_q = (state.get("metadata") or {}).get("user_question", "")

    # 1. 意图重写与泛化 (Query Rewrite)
    rewritten = await llm_provider.rewrite_intent(user_q)

    # 2. 向量字典相似度检索 (Vector ICD RAG)
    matched_codes = []
    if rewritten.disease_keywords:
        for kw in rewritten.disease_keywords:
            codes = await semantic_retriever.search_exact_icd(kw)
            matched_codes.extend(codes)

    # 3. 联邦图谱侧载 (Graph Sideloader)
    temp_table = None
    if rewritten.hospital_levels:
        temp_table = await federated_graph_sideloader.sideload_by_hierarchy(
            rewritten.hospital_levels
        )

    # 4. 将白盒口语对齐结果强行注入 State，为 Coder 提供"强制钢轨"
    alignment_result = {
        "disease_codes": matched_codes,
        "temp_table": temp_table,
        "strategy": rewritten.statistical_cutoff,
        "explanation": f"口语对齐完成：已映射疾病编码 {matched_codes}，侧载机构临时表 {temp_table}。"
    }
    state["metadata"]["semantic_alignment"] = alignment_result

    return {"schema_hint": alignment_result["explanation"], "temp_table": temp_table}
```

---

## 4. 预期 Benchmark 提分效益

| 评估维度 | 改进前 | 改进后 | 核心原因 |
| :--- | :--- | :--- | :--- |
| **Recall（召回率）** | 5 分 | 9.5 分 | 双阶段 SQL + 图联邦侧载，全量覆盖不漏检；零发现时输出负向证明。 |
| **Success（成功率）** | 6 分 | 10 分 | 双阶段 SQL 均真实执行，报告末尾强制留痕，100% 物理可解释。 |

---
*最新更新时间：2026-05-19*
