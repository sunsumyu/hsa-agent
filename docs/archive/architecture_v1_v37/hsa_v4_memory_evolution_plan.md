# HSA-Agent V4.0 企业级记忆系统演进计划

## 1. 愿景与目标
针对医保审计场景中“知识密度高”、“实体关系复杂”、“存在大量图片凭证”的特点，将现有的启发式记忆系统升级为**工业级认知中枢**。实现从简单的向量检索到“语义-关系-感知”三位一体的深度召回。

## 2. 核心架构演进 (V4.0)

### 2.1 混合排序引擎 (Rank Fusion Engine)
**现状**：基于关键词手动注入，路径单一。
**演进**：实现多维加权评分系统。
- **公式**：`FinalScore = (VectorScore * 0.7 + GraphScore * 0.3) * (0.8 + Importance * 0.4) * RecencyWeight`
- **逻辑**：
  - **VectorScore**：利用 FAISS/Milvus 保证语义泛化。
  - **GraphScore**：通过 Neo4j 关系推理补齐逻辑断层。
  - **Importance**：动态评估审计动作的价值（如：SQL 成功执行、发现巨额违规）。
  - **RecencyWeight**：采用指数衰减模型，保证近期政策/会话具有更高优先级。

### 2.2 主动式知识图谱构建 (Proactive KG Construction)
**现状**：Neo4j 节点需手动维护或依赖静态映射。
**演进**：在记忆写入阶段自动构建图关系。
- **任务**：
  - 集成实体提取组件（Entity Extractor），识别“违规类型”、“药品编码”、“医院级别”等核心实体。
  - 自动在 Neo4j 中建立 `(AuditPattern)-[:TARGETS]->(Entity)` 关系。
  - 实现“经验沉淀 -> 逻辑固化”的闭环。

### 2.3 多模态感知记忆层 (Perceptual Memory)
**现状**：仅支持文本，无法处理图片。
**演进**：引入 CLIP/CLAP 跨模态检索。
- **场景**：
  - **图像审计**：支持检索处方照片、机打发票截图。
  - **跨模态查询**：输入文本“查找关于某药品的发票”，召回相关的图像记忆项。
- **实现**：新增 `PerceptualMemory` 类，独立维护 `perceptual_image` 向量集合。

### 2.4 低延迟混合工作记忆 (L0 Mixed Working Memory)
**现状**：单纯的 FIFO 缓存，检索精度低。
**演进**：TF-IDF + 关键字匹配。
- **逻辑**：在 Redis/Memory 层不仅进行 Key 匹配，还进行轻量级的词法索引检索，防止向量检索在极短文本下的失效。

## 3. 实施路径 (Implementation Roadmap)

| 阶段 | 模块 | 关键动作 | 预计目标 |
| :--- | :--- | :--- | :--- |
| **Phase 1** | **Scoring System** | 重构 `app/core/memory/manager.py` 的排序逻辑 | 实现 Vector/Graph/Importance 的数值对齐 |
| **Phase 2** | **Auto-Ingestion** | 在 `add_memory` 中挂载实体提取流 | Neo4j 知识密度提升 200% |
| **Phase 3** | **Multimodal** | 引入 `sentence-transformers/clip-ViT-B-32` | 支持图片凭证的语义召回 |
| **Phase 4** | **Optimization** | 实现工作记忆的 TF-IDF 降级路径 | 审计会话首包延迟降低 15% |

## 4. 关键文件修改建议
- `app/core/memory/manager.py`: 核心调度与排序公式。
- `app/core/memory/types/semantic.py`: 知识图谱深度融合。
- `app/core/memory/types/perceptual.py`: (新) 感知记忆实现。
- `app/entity_extractor.py`: 扩展针对审计语义的提取规则。

---
**审批状态**: 待执行
**版本**: V4.0.0-Draft
