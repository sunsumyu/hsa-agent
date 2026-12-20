# RAG 扩写检索（MQE / HyDE / RRF / Rerank）排障与面试复盘笔记

> 沉淀自 2026-12-13 ~ 12-14 Argus-Agent 真实排障、消融实验与深模块重构过程。所有参数、日志与实验数据均来自真实源码与实跑记录，可直接用于后端 / AI Agent 面试复习。

---

## 一、Argus-Agent 真实 RAG 检索流水线全景

对应核心代码：
- 编排层：[app/core/rag/tool.py](../app/core/rag/tool.py)（`RAGTool.search_knowledge_expanded`）
- 扩写工具：[app/core/memory/rag_utils.py](../app/core/memory/rag_utils.py)（`generate_mqe_queries` / `generate_hyde_document`）
- 底层记忆检索器：[app/core/memory/types/semantic.py](../app/core/memory/types/semantic.py)（`SemanticMemory.recall`）
- 融合与精排：[app/core/rag/rag_fusion_ranker.py](../app/core/rag/rag_fusion_ranker.py)

默认参数：`limit=5`，`candidate_pool_multiplier=3`，每路传参 `pool_limit=15`。

| 阶段 / 通道 | 查询数 | 单路传参 / 底层实际取回 | 合计最多 | 是否调 LLM |
| :--- | :--- | :--- | :--- | :---: |
| **原问题 Dense** | 1 条 | 传参 `15` → 向量库查 `10` 条 + 图谱最多补 `5` 条 | 10~15 条 | 否 |
| **MQE 多查询扩展 Dense** | 3 条（`n=3`） | 每条传参 `15` → 向量库各查 `10` 条 + 图谱各最多补 `5` 条 | 30~45 条 | 仅扩写阶段调 1 次 |
| **HyDE 假设段落 Dense** | 1 段 | 传参 `15` → 向量库查 `10` 条 + 图谱最多补 `5` 条 | 10~15 条 | 仅扩写阶段调 1 次 |
| **BM25 全量独立稀疏召回** | 1 条（原始 `query`） | 与 Dense 并发检索 `VectorStorage.items` 全量租户语料（仅返回 `score > 0`），无命中/异常时回退为重排 `all_hits` | 最多 **15 条**（独立第 6 路榜单） | 否 |
| **RRF 融合截断（`k=60`）** | 5 路 Dense + 1 路 BM25 | 截取 `max(limit * 2, 20)` | **Top-20** | 否 |
| **线上 Rerank 精排** | 原始 `query` | `bge-reranker-v2-m3`（`0.5s` 超时降级回 RRF 顺序） | **Top-5** | 仅线上 Rerank API（未配 Key 时降级回 RRF） |

> 注：底层 `SemanticMemory.recall()` 的坑位切分公式：`effective_limit = max(int(limit), 1)`；当 `effective_limit >= 3` 时，`kg_reserve = min(5, max(effective_limit // 3, 1))`，`vec_limit = effective_limit - kg_reserve`；当 `effective_limit < 3` 时，`kg_reserve = 0`。

---

## 二、高频概念与面试追问（讲人话版）

### 1. RRF 倒数秩融合公式中为什么 `k=60`？

$$
\text{RRF\_Score}(d) = \sum_{m \in M} \frac{1}{k + \text{rank}_m(d)} \quad (k = 60)
$$

- **不直接把向量分和 BM25 分相加**：两路分数尺度完全不同（余弦相似度 0~1，BM25 可能是 0~30），硬加容易被极值带偏。
- **为什么取 `k=60`**：这是信息检索经典论文（Cormack et al., SIGIR 2009）的经验甜点值。`k` 起到平滑作用——既让多路都命中的文档稳定靠前，又避免某一路侥幸排第 1 就彻底压倒其他路。
- **Top-20 还是 Top-30**：没有绝对标准，取决于精排 API 预算和延迟上限。Argus 取 `max(limit * 2, 20)`（默认 Top-20），是把精排耗时压在 `0.5s` 兜底线内的工程取舍。

### 2. MQE / HyDE 和精排（Rerank）有什么区别？

- **MQE（多查询扩展）与 HyDE（假设文档嵌入）都在“粗排之前”**：负责把用户的口语提问翻译成专业术语或像法规原文一样的段落，目的是**把相关文档找全（提 Recall）**。
- **Rerank（精排）在“融合之后”**：拿着**用户的原始 `query`** 去和融合后的 Top-20 候选逐对打分（Cross-Encoder 深度交互），目的是**把最相关的排到最前面（提 Precision / MRR）**。

### 3. 为什么查“历史对话记忆”不走线上 Rerank API？

- 历史对话记忆走的是纯内存 **4 因子 `HybridReranker`**：
  - 向量基础相似度 `× 0.3`
  - 业务重要性权重 `importance × 0.4`
  - 时间衰减 `1 / (1 + 0.05 × 天数) × 0.1`
  - 中英文关键词硬匹配奖励（最高 `+0.3`）
- **三个原因**：
  1. **零延迟**：记忆召回是高频热路径，不能每轮多一次公网 API 往返；
  2. **隐私安全**：用户历史对话不必再发给第三方 Rerank 服务；
  3. **业务感知**：线上通用 Rerank 只看语义相关性，不知道“昨天刚存的法规条文”和“半年前的闲聊”哪个更重要、哪个更新。

### 4. 什么是“消融实验（Ablation）”？看今天真实数据

**消融（Ablation）** 就是“控制变量做减法对比”：多个模块叠在一起时，逐个关掉或只开其中一个，用实测数据看**到底是谁起了作用、谁在拖慢速度**。

真实留存数据：[scratch/mqe_hyde_ablation.json](../scratch/mqe_hyde_ablation.json)（2026-12-13 21:56，`BAAI/bge-small-zh-v1.5`，4 条口语化医保审计查询，脚本中手动传 `MQE n=2`）：

| 模式 | Hit@1 | Hit@3 | Hit@5 | MRR | 平均 LLM 耗时 |
| :--- | :---: | :---: | :---: | :---: | :---: |
| 1. 基线（不带扩展） | 50% | 75% | 100% | 0.6750 | `0 ms` |
| 2. 只带 MQE（`n=2`） | 75% | 75% | 100% | 0.8125 | `6,118 ms` |
| 3. 只带 HyDE | 75% | 100% | 100% | 0.8333 | `7,268 ms` |
| 4. MQE + HyDE 全开 | 75% | 100% | 100% | 0.8333 | `13,386 ms` |

**真实扩写示例**（原问题：`拿别人的医保卡去医院看病买药，或者把药倒卖赚钱违规吗？`，目标法条：`第十四条`）：
- **MQE**：改写为“冒用他人医保凭证就医购药”“将医保药品转售牟利”等同义专业问句；排名从 **第 5 → 第 4**。
- **HyDE**：先编一段类似《医疗保障基金使用监督管理条例》的条文段落，拉近和法条库向量的距离；排名从 **第 5 → 第 3**。
- **工程结论**：只开 HyDE 就达到了与“全开”相同的 MRR（`0.8333`）和 Hit@3（`100%`），却少了一半 LLM 耗时；而且案例 1 的 MQE 曾抖动到 `18.4s`，暴露了没有超时熔断的风险。

### 5. 为什么成熟的主流 Agent 不会有“双重 HyDE”？

- **主流原则**：Query Transformation（MQE / HyDE / Step-Back）**只放在编排层（检索前）做一次**；底层的向量库 / 记忆存储必须是**纯粹检索器**（给什么文本就查什么向量，默认绝不偷偷调大模型）。
- **双重 HyDE 的 3 个硬伤**：
  1. 延迟和 Token 成本暴增（本项目中从 2 次 LLM 膨胀成 `1+1+5 = 7` 次）；
  2. 语义漂移（把已经扩写好的问句甚至 HyDE 假设段落“再假设一遍”）；
  3. 排查失真（上层以为只开了 1 次 HyDE，底层还在暗中调用）。

---

## 三、本次真实排障与重构全记录（5 个硬核 Bug）

| # | 发现的问题 | 根因 | 修复方案 | 状态 |
| :---: | :--- | :--- | :--- | :---: |
| 1 | `SemanticMemory.recall` 忽略 `limit` | 硬编码 `search(..., limit=10)`、`extra[:5]`、`return results[:15]` | 按 `effective_limit` 动态切分 `vec_limit` 和 `kg_reserve` | 已提交 `213b099` |
| 2 | 缺省 `importance` 压过法规与经验 | `MemoryItem.importance` 默认 `1.0`（高于法规 `0.9`、案例 `0.8`） | 默认值改为 `0.5`，图谱补齐项显式设 `importance=1.0` | 已提交 `213b099` |
| 3 | 图谱补齐构造 `MemoryItem` 缺必填字段 | 漏传 `memory_type="semantic"`，命中关键词（性别/妇科等）会触发 Pydantic `ValidationError` | 补上 `memory_type="semantic"` 并加回归单测 | 已提交 `213b099` |
| 4 | `HyDE` 误走思考模型端点 + 链路全串行 + 无超时 | `role="coder_light"` 未在 `role_configs.json` 登记，默认回落到开着 `thinking_budget_tokens: 1024` 的 `ppio-premium`；`tool.py` 串行 `await`；MQE 未剥离 `查询1：` 前缀 | 统一改为 `role="planner_light"`（`disable_thinking: true`）；`MQE/HyDE` 与多路 `recall` 改 `asyncio.gather(..., return_exceptions=True)`；增加 `asyncio.wait_for` 超时降级；正则剥离 `查询1：` / `Query 1:` / `3、` 等前缀 | 已提交 `213b099` |
| 5 | **隐藏的双重 HyDE + 超时偏紧 + 缺耗时日志** | `SemanticMemory.recall` 默认 `use_hyde=None` 自动偷调 LLM，且内置了重复 `_generate_hyde_context`；实测热态 `ppio-lightweight` 单次耗时 `3.6s~4.17s`，`5.0s` 易误杀；缺少分步耗时日志 | `recall()` 默认 `use_hyde: bool = False`（默认纯检索器）；`_generate_hyde_context` 委托 `rag_utils.generate_hyde_document`（单一事实源）；默认 `timeout` 放宽至 `8.0s`；为 `MQE` / `HyDE` 的成功/超时/失败补齐精确毫秒耗时日志 | 已改完验证，待提交 |

---

## 四、真实实跑日志对照（Before vs After）

均使用同一真实查询：`拿别人的医保卡去医院看病买药，或者把药倒卖赚钱违规吗？`

- **改造前（存在双重 HyDE）**：
  - Step 1：`MQE` / `HyDE` 因冷启动 + `5.0s` 偏紧超时降级，但验证了 `planner_light → ppio-lightweight` 绑定生效。
  - Step 2：仅查 `ORIG` 1 路却花了 **`3,668 ms`**——日志实锤 `semantic.py:139` 内部偷偷又打了一次 HyDE 大模型（`Input: 74 / Output: 42 tokens`）。
- **改造后（默认 `use_hyde=False` + `timeout=8.0s`）**：
  - Step 1：`MQE (n=3)` 成功生成 3 条干净的专业问句（无前缀污染），API 实际耗时 **`4.17s`**（`Input: 65 / Output: 76 tokens`，成本 `$0.0001`）：
    1. `借用他人医保卡就医购药，或将医保药品转卖牟利，是否违反医保规定？`
    2. `冒用他人医保卡就诊开药，以及倒卖医保药品获利，是否属于违规行为？`
    3. `使用非本人医保卡看病买药，或转售医保药品赚取差价，是否触犯医保监管规定？`
  - Step 2：4 路并发查本地空向量库 **`0 ms`**，**彻底消除隐式 LLM 调用**。

---

## 五、面试 60 秒 STAR 回答模板

> **S（背景）**：我在优化 Argus-Agent 的医保法规 RAG 链路时，发现一次知识检索经常要 **6~13 秒**（长尾甚至 **18 秒**），而且底层召回条数和传参对不上。
>
> **T（目标）**：定位真实延迟瓶颈，把检索链路改造成符合主流工程规范的低延迟、可降级架构，并保证效果不退化。
>
> **A（行动）**：
> 1. 先做 **4 组消融实验** 量化收益与成本，发现 HyDE 贡献了主要增益（MRR `0.675 → 0.833`），而耗时失控源于配置与编排缺陷。
> 2. 查配置抓出 **`HyDE` 漏配角色 `coder_light`**，导致回退到开了 `thinking_budget_tokens: 1024` 的端点；将其统一收口到 `planner_light`（`disable_thinking: true`）。
> 3. 把 `MQE + HyDE` 扩写和多路向量 `recall` 从串行改为 **`asyncio.gather` 并发**，补上单路超时降级（`8.0s`）、异常隔离与毫秒级分步耗时日志，同时修复了 `SemanticMemory.recall` 硬编码 `limit`、`MemoryItem.importance` 默认 `1.0` 和漏传 `memory_type` 三个隐患。
> 4. 线上实跑抓包进一步揪出 **双重 HyDE**（底层 `SemanticMemory.recall` 默认自动偷调 LLM），按“编排层扩写一次、底层纯检索器”原则将 `use_hyde` 默认改为 `False`，并把 HyDE 收敛到单一事实源。
>
> **R（结果）**：底层 `recall` 阶段从暗耗 **`3,668 ms`（1 路）降到 `0 ms`（4 路并发纯检索）**，单次请求 LLM 调用数从最差 **7 次降到最多 2 次**，所有边界与降级路径均由离线单测锁定（相关套件全绿）。

---

## 六、易混淆点自查清单（面试防踩坑）

1. **为什么 Step 2 日志显示 `0 ms`？** → Step 2 是纯查向量库（`use_hyde=False`），本地 FAISS 库为空所以 `<1 ms`；LLM 生成耗时看 Step 1（已单独补上 `🔎 [MQE]` / `🧠 [HyDE]` 毫秒日志）。
2. **“单例只初始化一次”指什么？** → 是指 **算力池 / 本地端口探测（Ollama/vLLM）的冷启动** 只在启动时做一次，**不是**指 HyDE 只生成一次（HyDE 必须跟着每次不同问题现生成，但在**单次请求内**只调 1 次）。
3. **线上没配 Rerank API Key 怎么办？** → 自动降级回 RRF（`k=60`）排序顺序；有 Key 且超过 `0.5s` 超时同样降级回 RRF，保证检索不阻塞。

---

## 七、21/21 全语料覆盖实测总表（含软硬双限与本地 Rerank）

基于 `data/knowledge_base/regulations/official_chunks_preview.json`（共 21 条切片，100% 覆盖）+ 底座向量模型 `BAAI/bge-small-zh-v1.5` + 逐题增量缓存（`scratch/mqe_hyde_llm_cache.json`）：

| 阶段 | Hit@1 | Hit@3 | Hit@5 | MRR | 额外成本（RMB） |
| :--- | :---: | :---: | :---: | :---: | :---: |
| **1. 基线（仅 Dense）** | 76.2% | 90.5% | 95.2% | `0.8468` | `¥0` |
| **2. Dense + BM25** | 76.2% | 90.5% | 95.2% | `0.8532` | `¥0` |
| **3. +BM25 + MQE（`n=2`）** | 85.7% | 95.2% | 100.0% | `0.9087` | 约 `¥0.0001 / 题` |
| **4. +BM25 + HyDE** | 90.5% | 95.2% | 95.2% | `0.9365` | 约 `¥0.0002 / 题` |
| **5. 全开 RRF（+BM25+MQE+HyDE）** | 90.5% | 95.2% | 100.0% | `0.9405` | 约 `¥0.0003 / 题` |
| **6. 全开 + 本地 `BAAI/bge-reranker-base`** | **90.5%** | **100.0%** | **100.0%** | **`0.9524`** | **`¥0`（纯本地）** |

### 关键实证记录
- **最难题 `[第十二条]` 全程爬升**：`Rank 12`（仅 Dense）→ `6`（+BM25）→ `4`（+MQE/RRF）→ `2`（+`bge-reranker-base`）；21 题里 **19 题第 1、其余 2 题全部第 2**，全程零回退。
- **软 Prompt + 硬 `max_tokens` 双限 A/B（4 题实测）**：`HyDE`（`≤100 字`, `max_tokens=200`）均值从 **`174.0 字 → 57.5 字`（压缩 67%）**；`MQE`（`≤25 字`, `max_tokens=128`）热态从 **`63.7 字 → 31.3 字`（压缩 51%）**，热态单次输出最小压至 `18~21 Tokens`。
- **真实人民币成本核算**（`ppio-lightweight`：输入约 `¥0.0010 / 千 tokens`，输出约 `¥0.0040 / 千 tokens`）：Batch 3 新生成 9 题（16 次成功返回，1,592 Tokens）合计 **`¥0.0027`**，单题约 **`¥0.0003`**。
- **Rerank 落地边界**：
  - `app/core/rag/rag_fusion_ranker.py` 已同时兼容 SiliconFlow/Cohere/Jina 与阿里云百炼 DashScope `gte-rerank`（`output.results`）；
  - 实测当前 `.env` 的 `BAILIAN_API_KEY` 在百炼 Rerank 上返回 `401 Unauthorized`，降级兜底 `21/21` 零崩溃；
  - 本地 CPU 跑 `BAAI/bge-reranker-base`（`1060.68 MB`，经 ModelScope `--noproxy "*"` 下载至 `M:\AI_Cache\modelscope\bge-reranker-base`）实测 **`P50 = 4,618 ms` / `P95 = 5,141 ms`**，适合离线评测；线上低延迟需 GPU 部署或有效线上 Rerank API Key。
- **评测数据集规模参考**：21 条小语料做到 21~40 题已覆盖完毕；真实生产环境建议 50~100 题做消融、100~300 题做分层 Golden Set（50% 高频主路径 + 30% 困难长尾 + 20% 安全拒答）。

---

## 八、线上 PPIO Rerank 实测、Keep-Alive 4.2 倍提速与选型补充

### 1. 为什么加了本地 `bge-reranker-base`，`Hit@1` 还是 `90.5%`？
- **其实有提升**：`Hit@3` 从 **`95.2% → 100.0%`**，`MRR` 从 **`0.9405 → 0.9524`**（`[第十二条]` 从第 4 → 第 2，全程 0 回退）。
- **`Hit@1` 没动的原因**：① 21 题里 RRF 已拿了 19 题第 1（天花板效应）；② 仅剩的 `[第十二条]` 与 `[第十八条]` 存在跨条文语义重叠（都涉及“检查与配合”）；③ `base`（278M）体量较小，且干扰语料仅 21 条。

### 2. PPIO 线上 `baai/bge-reranker-v2-m3` 21 题实测（`https://api.ppio.com/openai/v1/rerank`）
- PPIO 目前**仅上架 `baai/bge-reranker-v2-m3`**（不在 `/v3/openai/models` 列表中；其余 `bge-reranker-large/base`、`qwen3-reranker-0.6b/4b/8b`、`jina-reranker-v2`、`bce-reranker-base_v1` 均返回 `404 MODEL_NOT_FOUND`）。

| 方案 | Hit@1 | Hit@3 | Hit@5 | MRR | P50 耗时 | P95 耗时 | 降级 |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **旧 RRF 全开**（无精排） | 90.5% | 95.2% | 100.0% | `0.9405` | `0 ms` | `0 ms` | — |
| **本地 `bge-reranker-base`**（¥0） | 90.5% | **100.0%** | 100.0% | **`0.9524`** | `4,618 ms` | `5,141 ms` | `0/21` |
| **线上 PPIO `baai/bge-reranker-v2-m3`**（每次新建连 + Top-20） | 90.5% | 95.2% | 100.0% | `0.9405` | `3,623 ms` | `6,586 ms` | `1/21` |

### 3. Keep-Alive 连接池 + `Top-15` 收口：延迟暴降 76%（快 4.2 倍）
定位到线上精排高达 `3.6s` 的核心原因是 **`rag_fusion_ranker.py` 每次都新建 `httpx.AsyncClient`（重复 TCP/TLS 握手 + 本机代理往返）**，同时一次性送了 20 条候选文档。

改造内容：
- `app/core/rag/rag_fusion_ranker.py`：按事件循环复用 Keep-Alive `httpx.AsyncClient` / `httpx.Client`；新增 `RERANK_TIMEOUT_S` 环境变量读取（默认 `0.5s`，本地 `.env` 配为 `2.0s`）；针对 `ppio.com` / `ppinfra.com` 自动复用 `PPIO_LLM_API_KEY`。
- `app/core/rag/tool.py`：精排候选池从 `max(limit * 2, 20)` 收敛为 **`max(limit * 2, 15)`**。

| 题目（前 5 题同台对比） | 旧（新建连接 + Top-20） | 新（Keep-Alive + Top-15） | 降幅 |
| :--- | :---: | :---: | :---: |
| `[1/5]` 第十四条（首次建连） | `2,826 ms` | `3,097 ms` | 首次握手 |
| `[2/5]` 第十条 | `2,153 ms` | **`935 ms`** | **-57%** |
| `[3/5]` 第二十五条 | `3,623 ms` | **`874 ms`** | **-76%** |
| `[4/5]` 腹腔镜胆囊切除术 | `4,398 ms` | **`521 ms`** | **-88%** |
| `[5/5]` 重症监护病房特级护理 | `2,315 ms` | **`659 ms`** | **-72%** |
| **热态均值（第 2~5 题）** | **`3,122 ms`** | **`747 ms`** | **-76%（快 4.2 倍）** |

### 4. 面试高频补充：特定领域精排多少条 & 模型怎么选？
- **精排候选数量**：通用轻问答常取 `Top-10 ~ 15`；**法律 / 医保审计 / 金融合规**等高严谨度领域通常取 **`Top-15 ~ 30`**（因为“总则 + 例外但书 + 罚则”常分散在多条法条里，收太窄易漏例外），最终喂给 LLM 控制在 `Top-5 ~ 8`。
- **主流平台免费/精排现状（2026-12 实测与核查）**：
  - **硅基流动 SiliconFlow**：`BAAI/bge-reranker-v2-m3` 长期免费（限速内），且上架了 `Qwen3-Reranker-0.6B/4B/8B`（兼容 `/v1/rerank`）。
  - **阿里云百炼 DashScope**：新户 90 天免费对话 Token 包；旧 `gte-rerank` 逐步下线，现推 `qwen3-rerank` / `gte-rerank-v2`（通常独立计费约 `¥0.5~0.8 / 百万 tokens`）。
  - **火山引擎方舟**：新户约 50 万对话/Embedding Tokens，专用 Rerank 以控制台定价为准。
- **本地开源 Rerank 对比**：
  - `gte-rerank-v2`：闭源仅云端 API，不可本地下载。
  - `gte-multilingual-reranker-base`（306M Encoder，ModelScope 可下）：本地 CPU 最快，支持 8K 上下文。
  - **`Qwen3-Reranker-0.6B`**（600M Decoder，ModelScope 可下）：**支持自定义领域 `instruction`**（可明确要求优先处罚依据/例外但书而非原则条款），最适合法律/医保审计，但纯 CPU 推理慢于 Encoder。

---

## 九、四方精排终极 PK（医保 21 题）与真实 60,265 条全量法律库实测

### 1. 医保域 21 题四方精排终极成绩单（同池 `Top-15` 公平对比）

| 方案 | 样本数 | 语料库 | Hit@1 | Hit@3 | Hit@5 | MRR | P50 耗时 | 成本 |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **旧 RRF 全开**（无精排） | `21` | `21` | 90.5% | 95.2% | 100.0% | `0.9405` | `0 ms` | 约 `¥0.0003/题` |
| **本地 `bge-reranker-base`**（CPU） | `21` | `21` | 90.5% | **100.0%** | 100.0% | `0.9524` | `4,618 ms` | `¥0` |
| **线上 PPIO `baai/bge-reranker-v2-m3`**（Keep-Alive） | `21` | `21` | 90.5% | 95.2% | 100.0% | `0.9405` | **`747 ms`** | 极低按量 |
| **本地 `Qwen3-Reranker-0.6B`（带领域 `instruction`）** | `21` | `21` | **100.0%** | **100.0%** | **100.0%** | **`1.0000`** | `32,266 ms`（CPU `fp32`） | **`¥0`** |

- 两道难住其他所有方案的跨条文歧义题全被 `Qwen3-Reranker-0.6B` 拿下：
  - `[第十二条]`：`RRF=4 → bge-base=2 → PPIO v2-m3=4 → Qwen3-0.6B=1`（得分 `0.9961`）
  - `[第十八条]`：`RRF=2 → bge-base=2 → PPIO v2-m3=2 → Qwen3-0.6B=1`（得分 `0.9973`）
- **工程结论**：指令型重排适合垂直法条/医保域；但纯 CPU `fp32` 跑 Decoder（`32.3s/题`）只适合离线评测，线上需云端 API 或 GPU `fp16` 私有部署。

### 2. 法律域从“68 条种子库”切到“60,265 条真实全量库”
- **种子库（68 条）实测**：`domains/legal/registry/`（24 法条 + 33 要件 + 11 最高法案例），8 大案由 × 8 题，花费 **`¥0.0035`**（单题 `¥0.00044`）。
  - 仅 `Dense` Top-1：`7/8 (87.5%)`；`全开 + PPIO v2-m3`：`8/8 (100.0%)`，`P50 = 561 ms`、`0/8` 降级。
  - 局限：68 条干扰项太少，不能代表生产强度。
- **真实全量库（`F:\chain\rag-pdf-project\data\law_rag_index`：`3,643` 份清洗后法规 → `60,265` 条切片 × `512` 维向量）裸测**：

| 对比项（同 8 题，样本数 `8`，语料库 `60,265`） | Top-1 精准命中 | 延迟 |
| :--- | :---: | :---: |
| **仅 `Dense`** | **`2/8 (25.0%)`** | `P50 = 45 ms` |
| **`BM25 + MQE + HyDE + RRF + PPIO v2-m3`** | **`6/8 (75.0%)`**（翻 3 倍） | `Rerank P50 = 663 ms`、`0/8` 降级 |

- 典型逆转：`买卖合同`（2000 批复抬头 → 违约金调减）、`劳动争议`（工会法偏题 → 未通知工会解除赔偿）、`公司人格`（1992 合伙复函 → **2023 新《公司法》第二十三条**）、`知识产权`（清算隐匿财产罪 → 反不正当竞争解释商业秘密赔偿）。

### 3. 全量实测暴露的 3 个生产根因 & 全局架构修复（Matt 原则）
不在 `argus-agent` 侧写下游补丁，全部回到 **`rag-pdf-project` 源头深模块** 根治：
1. **新建效力与标题单一事实源 `python/rag/law_validity.py`**：
   - 统一发文机关黑名单（`"最高人民法院"`、`"中华人民共和国主席令"`、`"公告"` 等）；
   - 确定性不变量：`abolished_date` 或 `superseded_by` 非空 ⇒ `is_active` 必为 `False`；
   - 内置 2021《民法典》及法释〔2020〕16 号废止/替代清单校准规则。
2. **修复入库标题截断 `python/rag/structure_chunker.py`**：先过滤非法规实体抬头，再与文件名法名对齐。
3. **检索引擎默认现行有效门禁 `python/rag/retriever.py`**：`_load_chunks()` 自动校准台账与历史截断标题；`search` / `search_semantic` / `search_hybrid` 默认 `is_active=True` + 排除 `promulgation/toc/appendix`（支持 `include_abolished=True` 查历史溯及力）。
4. **验证结果**：
   - 回归单测 `test_law_validity_and_title_guard.py` 等 4 套件：**`21 passed in 3.85s`**；
   - 真实 60,265 条库经 `Retriever.search_hybrid()` 复测：残余 `"最高人民法院"` 截断标题 **`0 条`**，自动屏蔽废止旧法 **`12,333 条`**，`[6/8 房屋租赁]` 彻底告别《融资租赁解释》错配，命中 2020-12-29 现行《城镇房屋租赁合同解释》。
   - 发现 1 处语料缺口：库内缺 2020-12-29 修订版《民间借贷规定》PDF，需后续补入。

### 4. 生产上线评测合格线速查
- **法条/规则库**：几千 ~ 几万条（如本次 `60,265` 条切片）；裁判文书库才是几十万 ~ 几千万篇。
- **消融集**：`50 ~ 100` 题（单题权重 `1%~2%`）。
- **上线金标准集（Golden Set）**：`100 ~ 300` 题分层抽样（**50% 高频主路径 + 30% 困难/跨条文歧义 + 20% 拒答与安全边界**），同时验收 `P95` 延迟与故障平滑降级。

---

## 十、60k 全量法律库生产攻坚实录（子集点积、乱码防误废止、快慢双轨与 50 题终极验收）

### 1. 五大系统级架构加固（`rag-pdf-project` + `argus-agent` 联调闭环）
1. **窄过滤子集点积 + 布尔掩码缓存**：`Retriever._get_filter_mask()` 缓存 `(mask, active_idxs)`；当元数据过滤（如 `doc_domain`、`doc_title`）命中率 `<= 30%` 时，仅计算 `self.matrix[subset_idxs] @ qv`，空过滤直接短路返回 `[]`（`doc_domain="民商合同"` 仅占 `6.56%`，实测提速 **3.15x**，`P50 = 1.64ms`；`doc_title="中华人民共和国民法典"` 仅 `1.82%`，`P50 = 0.75ms`）。
2. **索引防缩水覆盖门禁 + 分批断点落盘**：`Retriever.build_index()` 新增 `_guard_against_index_shrink()`，防止默认小语料（4,746 条）误覆盖 60k 全量索引；`DenseIndex.fit()` 新增 `checkpoint_every=1024` 断点缓存落盘。
3. **字体乱码识别与防误废止旧版**：全库 1,819 部法规扫出 **37 部**有效汉字占比 `< 35%` 的 CID 乱码坏文件（多为 `0.0`），其中 **12 部**此前把清晰旧版误标废止（含 2012《刑事诉讼法》）；在 `law_validity.py` 新增 `detect_corrupted_sources()` 并让 `RagPdfIndexAdapter._ensure_registry_meta()` 直接复用校准后台账，彻底恢复清晰法典。
4. **跨库降级与防跨法数字串台**：`law_rag_tools.py` 新增 `_relax_filter_steps()`（细粒度过滤零命中时按 `doc_domain -> 全库现行有效` 逐级放宽），每条 `[CITE:...]` 证据强制附带 `[法规 | 版本 | 层级 | 来源]` 独立身份牌并声明严禁跨法规合并数字。
5. **快轨优化（默认不开 MQE/HyDE）+ `< 0.15` 低分自救**：精排候选池从 `20` 统一收口至 `max(limit * 2, 10)`（`Top-10` 池消除超时），`law_metadata_guard.py` 增加程序性改序号/部分废止决定 `-0.25` 降权；仅当 `top1_rerank < 0.15` 时触发单次要素抽取自救，并在报告输出 `⚠️ [低置信度]` 提示上层指定 `doc_title` 重查或反问澄清。

---

### 2. 常规 50 题生产对比表（60,265 条库，双校验 GT：等价法条组 + 正文核心词）

| 模式 | 样本 | Hit@1 | Hit@3 | Hit@5 | MRR | `dead_top5` | P50 耗时 | P95 耗时 |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **1. 基线（仅 Dense）** | 50 | 80.0% | 96.0% | 98.0% | `0.8783` | **0** | **31.6 ms** | 46.5 ms |
| **2. Dense + BM25（¥0）** | 50 | 70.0% | 96.0% | 98.0% | `0.8240` | **0** | **39.6 ms** | 59.9 ms |
| **3. 快轨 + 本地 `Qwen3-Reranker-0.6B-ONNX-Q4`** | 50 | 86.0% | 96.0% | 96.0% | `0.9100` | **0** | 35,750.0 ms | 54,352.6 ms |
| **4. 最终版快轨 + PPIO `bge-reranker-v2-m3`（Top-10池+低分自救）** | **50** | **92.0%** | **98.0%** | **98.0%** | **`0.9500`** | **0** | **1,691.5 ms** | 6,064.1 ms |
| **4'. 同上（剔除 `#43` 库外缺书缺口，49 题）** | **49** | **93.9%** | **100.0%** | **100.0%** | **`0.9694`** | **0** | 1,691.5 ms | 6,064.1 ms |
| **5. 快轨 + 百炼 `qwen3.7-text-rerank`（Top-10池）** | 50 | **96.0%** | 96.0% | 96.0% | **`0.9600`** | **0** | **287.0 ms** | **578.6 ms** |

> [!NOTE]
> `ONNX-Q4` 量化 + 8 线程把本地 `Qwen3-Reranker-0.6B` 单题 CPU 耗时从 PyTorch `fp32` 的 `278s` 压到 `25.9~32.9s`（提速 ~10 倍），但纯 CPU 仍不适合交互在线；线上默认走 **快轨 PPIO `bge-reranker-v2-m3`（1.69s）** 或 **百炼 `qwen3.7-text-rerank`（287ms）**，98% 常规请求零大模型扩写费。

---

### 3. Hard 长尾 10 题实测与面试高频追问
- **Hard 10 题**（纯口语/多跳/但书/同词异数/缺书）：快轨 `Hit@1 = 70.0%`、`Hit@3 = 80.0%`、`MRR = 0.7500`（剔除故意设计的 `H9` 缺书后 9 题 `Hit@1 = 77.8%`、`Hit@3 = 88.9%`）。
- **核心面试结论**：
  1. **为什么 80%~98% 的请求不该全开 MQE/HyDE？** → `Dense + BM25`（~40ms）已能保证 `Hit@3 = 96%`，真正把 `Hit@1` 从 `70%~78%` 拉到 `92%~96%` 的是 **Cross-Encoder 精排**；全开 MQE/HyDE 只多增 2~3 秒延迟。采用 **`top1_rerank < 0.15` 置信度熔断**，既省掉 98% 的扩写 Token，又能在极端长尾题触发 `⚠️ [低置信度]` 引导上层用 `doc_title` 点杀或反问澄清。
  2. **为什么不为了 1~2% 极难长尾去换 60k 向量底座？** → 常规 49 题 `Hit@3/Hit@5` 已达 `100%`，长尾语义歧义（如 `H1` “转账 vs 合伙出资”）应靠 **低置信度检测 + 上层 Agent 反问确认案由 + `doc_title` 子集过滤** 解决，而非重编全库向量。
