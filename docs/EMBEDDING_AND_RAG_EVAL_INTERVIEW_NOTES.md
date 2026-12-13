# Embedding 与 RAG 检索评测实战笔记（面试学习沉淀）

> **更新时间**：2026-12-14 01:03 (UTC+8) ｜ **实验周期**：2026-12-13 ~ 2026-12-14  
> 本文档沉淀自 `argus-agent` 与 `rag-pdf-project` 联合排查、配置化改造、全量索引重建与多轮消融实验的**真实过程与实跑数据**，用于面试复盘与 RAG 工程学习。所有数字均来自本机实测日志，未做任何夸大或估算。

---

## 一、1 分钟讲人话：Embedding 在项目里做什么？

一句话：**把文字（或图片）变成一串“语义坐标”（向量），让系统能按“意思相近”而不是“字面一模一样”去检索。**

在 `argus-agent` 与 `rag-pdf-project` 里，它实际承担以下 5 类场景：

| 业务场景 | 对应代码位置 | 大白话解释 |
| :--- | :--- | :--- |
| **1. 搜医保法规 / PDF 原文** | [tool.py](file:///f:/chain/argus-agent/app/core/rag/tool.py#L65-L128) / [retriever.py](file:///f:/chain/rag-pdf-project/python/rag/retriever.py#L375-L469) | 几千上万条法条里按意思捞出最相关的几条喂给大模型当依据 |
| **2. 老问题直接复用历史 SQL** | [action_cache.py](file:///f:/chain/argus-agent/app/core/memory/action_cache.py#L339-L365) | 下次有人换个说法问几乎一样的问题（余弦相似度 ≥ 0.85），直接复用以前跑对的 SQL，省钱提速 |
| **3. 找最像的成功案例“抄作业”** | [experience.py](file:///f:/chain/argus-agent/app/core/memory/experience.py#L197-L231) / [semantic_memory.py](file:///f:/chain/argus-agent/app/core/memory/semantic_memory.py#L150-L184) | 遇到新问题先搜 1 条最像的历史成功案例作为 Few-shot 塞进 Prompt，提高 SQL 准确率 |
| **4. 存图片、搜图片** | [perceptual.py](file:///f:/chain/argus-agent/app/core/memory/types/perceptual.py#L24-L115) | 用 `clip-ViT-B-32` 把图片编码成向量，支持视觉资产存储与检索 |
| **5. 离线把法规书切块算向量存盘** | [chunk_and_ingest_corpus.py](file:///f:/chain/argus-agent/scripts/chunk_and_ingest_corpus.py#L156-L172) / [dense.py](file:///f:/chain/rag-pdf-project/python/rag/dense.py#L38-L64) | 提前批量算好向量落盘到 FAISS / `dense.npy` / Milvus，线上才能几十毫秒秒搜 |

> **补充（面试拓展）**：Embedding 不止能做语义召回，还能用于**毫秒级意图路由（Semantic Router）**、**术语对齐（院内非标名 ↔ 医保标准目录）**、**语义去重/聚类**、**异常离群检测**以及**自动化评测语义相似度打分**。

### 核心术语极简对照
- **Dense（稠密向量）**：Embedding，负责**“按意思找”**（如“男患者做妇科检查”→“限女性使用”）。
- **Sparse（TF-IDF / BM25）**：传统算法，负责**“按字面关键词找”**（如精准搜“第二十五条”）。
- **RRF（倒数秩融合）**：把 Dense 和 Sparse 各自排出来的名次按 `1/(k+rank)` 合并成总榜。
- **MQE（多查询扩展）**：检索前让 LLM 把用户问题换几种专业说法，分别去搜再合并。
- **HyDE（假设性文档生成）**：检索前让 LLM 先“编”一段像法规原文一样的假设答案，拿这段话去搜（拉近“口语问题”和“书面法条”的语义距离）。
- **Rerank（精排）**：在粗排捞回的 Top-5 / Top-20 候选上，用 Cross-Encoder 模型对 `(问题, 候选条文)` 逐对精细打分重排。

---

## 二、工程改造：消除硬编码，双项目对齐配置契约

### 改造前的问题
- `rag-pdf-project` 早已收口在 [embedder.py](file:///f:/chain/rag-pdf-project/python/rag/embedder.py)，支持 `RAG_EMBED_MODEL` / `RAG_EMBED_BASE_URL` 切换本地 `BAAI/bge-small-zh-v1.5`（512 维）或远程 OpenAI 兼容 `/embeddings` API。
- `argus-agent` 却在 **4 处写死**了 `paraphrase-multilingual-MiniLM-L12-v2` 和 `384` 维，且有重复定义的 `LocalEmbeddingEngine` 类。

### 改造动作
1. [.env.example](file:///f:/chain/argus-agent/.env.example#L35-L44)：新增与 `rag-pdf-project` 对齐的 `RAG_EMBED_MODEL`、`RAG_EMBED_BASE_URL`、`RAG_EMBED_API_KEY`、`RAG_EMBED_DIM`、`RAG_EMBED_TIMEOUT`、`CLIP_EMBED_MODEL`。
2. [embedding.py](file:///f:/chain/argus-agent/app/core/memory/embedding.py)：统一收口 `LocalEmbeddingEngine`，支持本地模型与远程 `/embeddings` API 双模式切换；识别到 `bge-` 模型自动加中文查询指令前缀并做 `normalize_embeddings=True`；动态推断兜底维度（去除 `384` 硬编码）。
3. 清理重复硬编码：[semantic_memory.py](file:///f:/chain/argus-agent/app/core/memory/semantic_memory.py)、[model_manager.py](file:///f:/chain/argus-agent/app/infra/model_manager.py)、[perceptual.py](file:///f:/chain/argus-agent/app/core/memory/types/perceptual.py)、[chunk_and_ingest_corpus.py](file:///f:/chain/argus-agent/scripts/chunk_and_ingest_corpus.py) 全部复用统一单例 `embedding_engine`。
4. 新增离线单测 [test_embedding_config.py](file:///f:/chain/argus-agent/tests/unit/memory/test_embedding_config.py)（4 项通过）及静态质量审计 `ERROR: 0`。
5. 新增离线评测工具 [benchmark_embedding_models.py](file:///f:/chain/argus-agent/scripts/benchmark_embedding_models.py)（支持多模型对比 + `--ablation-mqe-hyde` 小样本消融）。

> **面试追问点：切换 Embedding 模型要注意什么？**  
> 不同模型的向量维度与语义空间不互通（例如 384 维 MiniLM vs 512 维 BGE）。切换模型后**必须同步清理并重建**所有本地 FAISS 目录、`action_cache.json`、Milvus 集合以及 `rag-pdf-project` 的 `dense.npy` / `embed_cache.npz`。

---

## 三、全部真实实测数据汇总

### 实验 1：医保法规小库（21 条切片 / 12 道口语化改写题，零 Token）
结果文件：[embedding_benchmark.json](file:///f:/chain/argus-agent/scratch/embedding_benchmark.json)

| 模型 | 维度 | Hit@1 | Hit@3 | Hit@5 | MRR | 建库耗时 (ms) | 单查耗时 (ms) |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `paraphrase-multilingual-MiniLM-L12-v2` | 384 | 83.3% | 91.7% | 91.7% | 0.8715 | 32,409.1 | 72.7 |
| **`BAAI/bge-small-zh-v1.5`** | **512** | **83.3%** | **91.7%** | **100.0%** | **0.8917** | **19,208.8** | **21.6** |
| `shibing624/text2vec-base-chinese` | 768 | 83.3% | 91.7% | 91.7% | 0.8715 | 39,150.0 | 202.3 |

**结论**：维度大（768 维）不一定更强或更快；`BAAI/bge-small-zh-v1.5` 精度和速度双第一（Hit@5=100%，单查仅 21.6ms）。

---

### 实验 2：医保法规小库 MQE / HyDE 四组消融（4 题，共 8 次轻量 LLM）
结果文件：[mqe_hyde_ablation.json](file:///f:/chain/argus-agent/scratch/mqe_hyde_ablation.json)（特意选入 2 道裸搜未进 Top-1 的硬题）

| 模式 | Hit@1 | Hit@3 | Hit@5 | MRR | 平均 LLM 扩展耗时 (ms) |
| :--- | :---: | :---: | :---: | :---: | :---: |
| `1. 基线（不带扩展）` | 50.0% | 75.0% | 100.0% | 0.6750 | 0.0 |
| `2. 只带 MQE (n=2)` | 75.0% | 75.0% | 100.0% | 0.8125 | 6,118.4 |
| **`3. 只带 HyDE`** | **75.0%** | **100.0%** | **100.0%** | **0.8333** | 7,267.6 |
| `4. MQE + HyDE 全开` | 75.0% | 100.0% | 100.0% | 0.8333 | 13,386.0 |

**关键发现**：
- 逐题看，难例「第十四条」（借卡买药/倒卖）从 `Rank=5` → MQE `Rank=4` → HyDE `Rank=3`；「第十条」（突击飞检）从 `Rank=2` → `Rank=1`。
- **只开 HyDE 性价比最高**（达到与全开相同的最高指标）；两路串行全开耗时翻倍（13.4s vs 7.3s），在真实生产里**不可接受**（后续应绑定极速小模型并改为低分按需触发 + 并发）。

---

### 实验 3：小样本反例 — 法律 Agent 本地法源标题（24 条 / 6 题，零 Token）

| 模型 | 维度 | Hit@1 | Hit@3 | Hit@5 | MRR | 单查耗时 (ms) |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| `paraphrase-multilingual-MiniLM-L12-v2` | 384 | **66.7%** | **100.0%** | **100.0%** | **0.8333** | 87.8 |
| `shibing624/text2vec-base-chinese` | 768 | **66.7%** | **100.0%** | **100.0%** | **0.8333** | 89.1 |
| `BAAI/bge-small-zh-v1.5` | 512 | 50.0% | 83.3% | **100.0%** | 0.7000 | **26.2** |

**面试讲点**：仅 6 道题时，**差 1 题指标就抖动 16.7%**，甚至出现与医保语料相反的排序——这就是为什么不能靠几道体感测试拍板选模型。

---

### 实验 4：1819 部全量法规库三路对比（**60,201 条真实切片 / 30 道跨案由口语题**，零 Token）
结果文件：[legal_full_benchmark.json](file:///f:/chain/argus-agent/scratch/legal_full_benchmark.json)（已预热 BGE 模型，测量热态延迟）

| 检索模式 | Hit@1 | Hit@3 | Hit@5 | MRR | 平均耗时 | Top-1 未命中 |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| `text`（纯 TF-IDF 关键词） | 50.0% | 73.3% | 83.3% | 0.6161 | 38.3 ms | 15 / 30 |
| **`semantic`（纯 BGE 语义）** | **80.0%** | 86.7% | **93.3%** | **0.8428** | **44.2 ms** | **6 / 30** |
| **`hybrid`（TF-IDF + BGE 混合融合）** | 66.7% | **93.3%** | **93.3%** | 0.7667 | 56.5 ms | 10 / 30 |

**极具说服力的核心结论**：
1. **在 60,201 条真实干扰库下，Embedding 带来质的飞跃**：`Hit@1` 从纯关键词的 **50.0% → 80.0%（+30%）**，`Hit@5` 从 **83.3% → 93.3%（+10%）**，`MRR` 从 **0.6161 → 0.8428**，而平均单查仅 **44.2 ms**。
2. **`hybrid`（等权 RRF）的双面性**：它把 **Hit@3 抬升到了 93.3%**（最适合粗排兜底不漏召回），但由于弱 TF-IDF 拥有与强 BGE 相同的排名票权，部分原本语义排第 1 的题被拉了下来（Hit@1 从 80.0% 降到 66.7%）。**生产解法**：提高语义轨融合权重，或在粗排 Top-5/Top-20 上叠加 Cross-Encoder Rerank 精排定 Top-1。

---

### 实验 5：60,201 条全量库 4 道难例 MQE / HyDE 消融（8 次轻量 LLM）
- 发现 `HyDE` 在切换到 `planner_light`（`ppio-lightweight`）后，单次耗时已从 **7.3s 压降到 ~2.6s**（快近 3 倍）。
- 这 4 道本身未进 Top-5 的难例在本次 4 组配置下均为 `0.0%`（提示除扩展外，还需检查语料切片边界、旧版法规措辞与关键词断言口径）。

---

## 四、真实踩坑复盘（面试高分 STAR 素材）

### 坑 1：静默降级让“混合检索”悄悄退化成了纯关键词
- **现象**：启动 `rag-pdf-project` 的 `8765` 服务并调用 `/api/search` 时，`mode=semantic` 返回全空，6 道法律题有 4 道 Top-1 全飘到了《营业性演出管理条例》。
- **根因（连环两个坑）**：
  1. 启动 `8765` 未设置 `RAG_INDEX_DIR=data/law_rag_index`，默认挂载到了测试 PDF 目录（`d2l` / `pumpkin_book` / 茅台年报）。
  2. 切换到真正的 `data/law_rag_index` 后，`chunks.json` 有 **60,201 条**，而 [dense.py](file:///f:/chain/rag-pdf-project/python/rag/dense.py) 对应的 `dense.npy` 只有 **`19,318 × 512` 行（32%）**；因行数不对齐，`Retriever` 的 `_dense_aligned()` 返回 `False`，**系统静默关闭了整条 BGE 语义路**，`hybrid` 自动退化为纯 TF-IDF。
- **修复与审计记录**（完整日志：[rebuild_audit_log.json](file:///f:/chain/rag-pdf-project/data/law_rag_index/rebuild_audit_log.json) / [rebuild_audit_log.txt](file:///f:/chain/rag-pdf-project/data/law_rag_index/rebuild_audit_log.txt)）：
  - 在纯 CPU（`batch=64`）上全量重算 **58,636 条**唯一文本向量（`cache miss: 0`；旧 `embed_cache.npz` 因历史文本哈希格式不同导致命中为 0）。
  - 每新增 **1,024 条**自动落盘一次 `embed_cache.npz` checkpoint 支持断点续算。
  - 最终耗时 **6,348.1s（约 1h 46m）**，平均吞吐 **9.24 条/秒**，`dense.npy` 从 `19,318 × 512`（37.7 MB）扩容至 **`60,201 × 512`（117.6 MB，净增 +40,883 行）**。

### 坑 2：Windows `mmap` 文件占用与切片源版本差异
- 收尾写盘时因脚本前面用 `mmap_mode="r"` 读过旧 `dense.npy` 未释放句柄，Windows 抛出 `OSError: [Errno 22]`。幸好每 1,024 条有 checkpoint 落盘，直接从 `embed_cache.npz` + `chunks.json` 在 2 秒内重新组装完成。
- 同时发现 `data/law_rag_index/chunks.json`（60,201 条）与 `data/law_processed_pm/agg/chunks.jsonl`（60,250 条）存在 49 行版本差，提醒生产部署必须保证切片源与向量索引同源。

---

## 五、面试高频 Q&A（可直接背诵的回答框架）

### Q1：你的 RAG 系统怎么评估检索效果？Hit@K 和 MRR 怎么看？
- **Hit@K**：前 K 条结果里有没有包含正确法条。**RAG 粗排最看重 Hit@5**（没进前 5 就彻底漏检，后面大模型再强也会幻觉）。
- **MRR（平均倒数排名）**：衡量**排序质量**（排第 1 得 1.0，第 2 得 0.5），越接近 1 说明正确法条越靠前。
- **单查延迟**：决定线上体感（我们本地 BGE 在 6 万条库上热态仅 **44.2ms**）。
- **样本规模红线**：10~20 题只够冒烟排错；30~50 题做初筛（误差 2%~3.3%）；**100~200 题且在全量真实干扰库上跑**才算生产定型（误差 < 1%）。题型需分层：带术语（30%）+ 纯口语无术语（40%）+ 邻近易混淆条款（30%）。

### Q2：为什么你的 `hybrid`（RRF）Hit@1 反而比纯 `semantic` 低？
- **实测数据**：60,201 条库 30 题上，`semantic` Hit@1=80.0%、`hybrid` Hit@1=66.7%，但 `hybrid` Hit@3=93.3%（高于纯语义的 86.7%）。
- **原因**：纯 TF-IDF 弱得多（Hit@1 仅 50%），等权 RRF 相当于让强弱两路“平权投票”，虽然保住了召回率（Hit@3 更高），但拉低了 Top-1 精度。
- **解法**：**两阶段漏斗**——粗排用 `hybrid` 或加权 RRF（如语义 0.7 / 关键词 0.3）保住 Hit@3/Hit@5 召回，再在 Top-5/Top-20 候选上用 **Cross-Encoder Rerank 精排**决定最终 Top-1。

### Q3：MQE 和 HyDE 有什么区别？线上怎么落地才不会太慢？
- **区别**：MQE 是把问题**改写成多条同义查询**（覆盖面宽）；HyDE 是让 LLM **先写一段像法条原文的假设答案**再搜（拉近口语和书面语距离）。
- **实测权衡**：医保小库上只开 HyDE 已达与全开相同的最高排名（Hit@3=100%, MRR=0.8333），全开多花一倍 Token 和延迟。
- **生产优化 3 原则**：
  1. 默认先走 **20~50ms 裸搜快速通道**（零 LLM 成本）；
  2. 仅当裸搜最高分低于阈值或为口语长问句时才**按需触发**；
  3. 绑定轻量极速模型（实测从 `ppio-premium` 7.3s 切到 `ppio-lightweight` 后压至 ~2.6s），多路同时开时用 `asyncio.gather` 并发。

### Q4：讲一个你排查过的 RAG 线上/联调故障？
- 直接讲上面的 **“静默降级案”**：用户反馈法规检索不准（总搜出无关条例）→ 排查服务启动参数与 `dense.npy` 维度 → 发现 `60,201` 条切片只建了 `19,318` 行向量导致 `_dense_aligned()` 失败并静默关闭语义路 → 引入分批 checkpoint（1,024 条/次）与结构化审计日志全量重建 `60,201 × 512` 向量 → 30 题全量实测将 Hit@1 从 **50.0% 提升至 80.0%**，单查热态 **44.2ms**。

### Q5：怎么省 Token 做 RAG 评测？
- **拆开测**：测 Embedding 模型对比和 `text` / `semantic` / `hybrid` 三路对比是**零 LLM Token** 的，可以直接跑 100~200 题；
- **难例聚焦**：测 `MQE / HyDE` 这种调用大模型的环节时，只把裸搜未进 Top-1 的难例挑出来跑，且每题只生成 1 次扩展文本在 4 组消融（基线 / +MQE / +HyDE / 全开）之间复用，把成本压到最低。
