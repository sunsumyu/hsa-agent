# 📖 HSA-Agent RAG 知识摄取与向量化处理流程深度解析

在 HSA-Agent 医疗审计系统中，将外部政策文件、法律法规和专家指南（如 PDF、Word、Excel）处理并写入向量数据库（FAISS）的流程，是一套专为医保审计设计的**企业级 RAG（检索增强生成）知识摄取与索引系统**。

本文档深度剖析这一过程中涉及的所有阶段、核心技术细节以及对应的代码文件路径。

---

## 🗺️ 整体流程全景图

下面是文档从原始 PDF 到物理入库的完整生命周期拓扑图：

```mermaid
graph TD
    A[原始 PDF / Office / Markdown 文档] -->|1. 物理层转换 RAGTool| B(Markdown 文本)
    B -->|2. 标题感知分割 split_paragraphs_with_headings| C(带 Heading Path 的段落列表)
    C -->|3. 智能 Token 切块 chunk_paragraphs| D(500 Token 结构化切片)
    D -->|4. 嵌入预处理 preprocess_markdown_for_embedding| E(降噪后的纯净语义文本)
    E -->|5. 本地高维向量化 LocalEmbeddingEngine| F(384维 稠密向量)
    F -->|6. L2归一化 & 物理存盘 VectorStorage| G[vector.index + metadata.pkl]

    style A fill:#f9f,stroke:#333,stroke-width:2px
    style G fill:#bbf,stroke:#333,stroke-width:2px
```

---

## 🛠️ 核心文件矩阵表

本流程由以下模块协同运作，保证了高内聚低耦合的架构设计：

| 模块名称 | 物理文件路径 | 关键类/函数 | 核心职责 |
| :--- | :--- | :--- | :--- |
| **入口控制层** | `app/core/rag/tool.py` | `RAGTool.add_document` | 外部调用入口，协调文本提取和记忆写入。 |
| **语义记忆逻辑层** | `app/core/memory/types/semantic.py` | `SemanticMemory.learn_document` | 编排结构化分块，组织 `MemoryItem` 批载荷。 |
| **核心算法库** | `app/core/memory/rag_utils.py` | `split_paragraphs_with_headings`<br>`chunk_paragraphs`<br>`preprocess_markdown_for_embedding` | 实现标题感知分割、中英混合 Token 估算、Markdown 降噪预处理。 |
| **物理存储层** | `app/core/memory/storage/vector.py` | `VectorStorage.add` | 执行向量 L2 归一化，基于 FAISS 实现内存 and 磁盘持久化。 |
| **统一嵌入层** | `app/core/memory/embedding.py` | `LocalEmbeddingEngine` | 封装本地 SentenceTransformer 模型，执行高效 dense 向量化。 |

---

## 🔍 核心步骤深度剖析

### 1. 物理层文件解析与 Markdown 转换 (Extraction)
*   **入口代码**：[app/core/rag/tool.py](file:///e:/chain/hsa-agent/app/core/rag/tool.py) 中的 `RAGTool._extract_content`
*   **技术细节**：
    *   系统集成了微软的 `markitdown` 库。该库能够高度还原 PDF、DOCX、XLSX 和 PPTX 等异构文档的排版结构，并将其格式化为标准的 Markdown 纯文本。
    *   如果环境未安装该库，系统会自动触发容错机制，将文本直接作为 txt 读取。

> [!NOTE]
> 使用 Markdown 作为中间桥梁不仅能够提取纯文本，还能完整保留文档的 `#`、`##` 等大纲结构，这是后续进行标题感知分块的前提。

---

### 2. 标题层次感知分割 (Heading-Aware Splitting)
*   **核心算法**：`split_paragraphs_with_headings`（位于 `app/core/memory/rag_utils.py`）
*   **技术细节**：
    *   为了防止文本切碎后丢失全局上下文（如某段话写着“严禁上述行为”，但不知道“上述行为”具体指代什么），算法对 Markdown 行级数据进行**大纲栈（Heading Stack）**扫描。
    *   当遇到以 `#` 开头的行时，根据 `#` 的数量计算当前标题级别，并动态调整当前的标题层级路径。
    *   段落内容与当前的层级路径绑定，最终生成如 `{"content": "...", "heading_path": "第三章 重复收费核查 > 第一节 诊查费规则"}` 的高维结构化段落。

---

### 3. 智能 Token 弹性分块 (CJK-Aware Chunking)
*   **核心算法**：`chunk_paragraphs` 与 `approx_token_len`（位于 `app/core/memory/rag_utils.py`）
*   **技术细节**：
    *   **中英混合 Token 估算器**：针对医保政策文档中大量的中英混排特点，系统采用物理校准算法，对中文字符赋予 `1.5` 的权重，英文/数字/标点赋予 `0.4` 的权重。比直接按 `len()` 字符数分块更加符合大模型（LLM）的 Tokenizer 实际行为。
    *   **滑动窗口切片**：以单个分块目标 `chunk_tokens=500`（脚本批量摄取时为 `600`）、段落重叠 `overlap_tokens=50` 为边界，将分割后的段落拼装成切片，确保切片物理边界不跨句，并带有前文重叠语义。

> [!TIP]
> 每一个 Chunk 切片均会继承最近的 `heading_path` 元数据。即使在大篇幅的政策条文中，切碎的 Chunk 在未来被召回时，依然能够向 LLM 完整自证“我是哪一条法规”。

---

### 4. 嵌入预处理与降噪 (Preprocessing & Cleaning)
*   **核心算法**：`preprocess_markdown_for_embedding`（位于 `app/core/memory/rag_utils.py`）
*   **技术细节**：
    *   在将分块的文本序列化转化为高维向量之前，必须将排版格式噪声剥离。预处理算法执行以下清洗工作：
        1.  **图片剥离**：利用正则表达式剔除 `![alt](url)` 图片标记。
        2.  **链接纯文本化**：将 `[文字](url)` 转换为纯 `文字`。
        3.  **HTML 剔除**：移除如 `<br>` 等 HTML 元素标签。
        4.  **修饰符脱色**：去除 `**`、`__`、`***` 等加粗、斜体符号。
        5.  **空白符归一**：将多余的回车换行、首尾空格压缩归一化。
    *   **目的**：使 Embedding 模型专注于纯粹的**业务和事实语义**，防止非文本样式符号造成向量空间偏移。

---

### 5. 本地高阶向量编码 (Embedding Generation)
*   **核心代码**：[app/core/memory/embedding.py](file:///e:/chain/hsa-agent/app/core/memory/embedding.py) 中的 `LocalEmbeddingEngine`
*   **技术细节**：
    *   系统使用单例模式挂载了基于 `sentence-transformers` 框架的本地模型 `paraphrase-multilingual-MiniLM-L12-v2`。
    *   该模型输出 `384` 维密集的浮点向量（Dense Vector），在中、英等多语言语义匹配上表现出极高的能效比，且完美实现本地离线安全摄取，数据完全不出域。
    *   若本地缺少相关依赖包，引擎自动降级为 Mock 模式（全零填充）以保障主业务链路不因异常崩溃。

---

### 6. FAISS 物理写入与持久化 (Ingestion & Storage)
*   **核心代码**：[app/core/memory/storage/vector.py](file:///e:/chain/hsa-agent/app/core/memory/storage/vector.py) 中的 `VectorStorage.add`
*   **技术细节**：
    1.  **L2 归一化**：通过 `faiss.normalize_L2(embeddings)` 对生成的切片向量进行 L2 归一化处理。
    2.  **构建相似度索引**：如果为首次冷启动，创建一个 `faiss.IndexFlatIP(dimension)` 物理索引。
        > [!IMPORTANT]
        > 在向量经过 L2 归一化后，内积检索（IndexFlatIP）所得到的值完全等同于**余弦相似度（Cosine Similarity）**，范围在 `[-1.0, 1.0]` 之间。
    3.  **大载荷元数据绑定**：将清理后的纯净文本存储为 Content，其余上下文属性打包进 `MemoryItem` 中：
        ```python
        MemoryItem(
            content=processed_content, # 纯净文本，用于嵌入计算与召回展现
            memory_type="semantic",
            importance=importance,
            metadata={
                "source": doc_name,            # 文件来源（如: 重复收费规定.pdf）
                "heading_path": heading_path,  # 大纲面包屑路径
                "tokens": tokens,              # 切片 Token 计数
                "raw_len": len(raw_content),   # 原始字符长度
                "ingestion_type": "rag_structured"
            }
        )
        ```
    4.  **物理落盘保存**：调用 `faiss.write_index` 生成向量检索硬件加速索引文件 `vector.index`；通过 `pickle` 序列化将 `MemoryItem` 数组持久化为 `metadata.pkl`。

---

## 💡 RAG 检索回溯 (Retrieval Flow)

当下一次审计员提问或智能代理进行合规性验证时，系统会逆向执行相似步骤：
1.  **HyDE 假设性描述生成**：Planner/Coder 利用大模型根据 Query 生成一段假设性专业审计段落。
2.  **MQE 查询扩展**：自动将用户的问题扩展为多组语义等价的专业话术。
3.  **向量查询**：将所有扩展话术进行 Embedding 向量化，并在 `VectorStorage.search` 中执行多租户（Tenant）隔离检索，以余弦相似度反排，最终完美定位最贴近的政策依据并推送给大模型。

---
*本文档由 HSA-Agent 架构审计团队维护 | 最新更新时间：2026-05-19*
