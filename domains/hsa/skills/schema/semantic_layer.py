"""
domains/hsa/skills/schema/semantic_layer.py
===========================================
[Matt Pocock Deep Module] 医保审计语义召回层深模块。

合并职责：
1. ``SemanticEncyclopediaParser``：医保审计百科 Markdown 解析与种子语义提取
2. ``SemanticHydeGenerator``：HyDE 假设性审计业务描述生成
3. ``SemanticPromptFormatter``：检索字段与防御性 Cast 建议 Markdown 表格格式化
4. ``SemanticRetriever``：统一向量/规则混合召回门面
"""
import json
import os
import re
from typing import Any, Dict, List, Optional

from loguru import logger

# [SSOT] 业务避坑指南统一归位至 app.core.memory.types.semantic
from app.core.memory.types.semantic import MetadataMappingLayer

_CORE_SEMANTIC_SEEDS = [
    {"table": "v_audit_hospital_monthly", "column": "total_amount", "desc": "医院报销排行榜，医疗机构总金额排名，费用趋势, 医院月度统计, 大盘数据"},
    {"table": "v_audit_patient_annual", "column": "annual_amount", "desc": "个人年度总费用，患者年度风险画像，高频就医, 跨院套现识别, 年度行为分析"},
    {"table": "fqz_all_yy_yd_1", "column": "setl_time", "desc": "结算时间, 入院时间, 就医结算日期, 年度统计, 跨年分析, 近几年"},
    {"table": "fqz_all_yy_yd_1", "column": "medfee_sumamt", "desc": "医疗总金额，结算金额, 费用总额, 统筹支付底盘, 高风险大额监控"},
    {"table": "fqz_all_yy_yd_1", "column": "hifp_pay", "desc": "统筹基金支付, 医保报销金额, 审计骗保监控对象, 核心违规金额"},
    {"table": "fqz_all_yy_yd_1", "column": "vix", "desc": "变异指数, 离散系数, 异常增长风险标识, 高风险指标, 离群点识别"},
    {"table": "fqz_all_yy_yd_1", "column": "psn_no", "desc": "个人编号, 患者 ID, 参保人标识, 人员轨迹分析"},
    {"table": "fqz_all_yy_yd_1", "column": "ipt_days", "desc": "住院天数, 入院时长, 分解住院风险"},
]


class SemanticEncyclopediaParser:
    """从医保审计百科文档中提取物理表及字段语义元数据"""

    _REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
    _DEFAULT_SCHEMA_FILE = os.path.join(_REPO_ROOT, "docs", "medical_audit_encyclopedia.md")

    def __init__(self, schema_file: Optional[str] = None):
        self.schema_file = schema_file or self._DEFAULT_SCHEMA_FILE
        self.model_name = "BAAI/bge-small-zh-v1.5"

    def extract_metadata(self) -> List[Dict[str, Any]]:
        """解析百科文档，提取全域 32 表分区业务含义与核心种子"""
        extracted_data = self._build_seed_items()
        if not os.path.exists(self.schema_file):
            logger.warning(f"百科字典文件缺失: {self.schema_file}，使用核心种子降级")
            return extracted_data

        try:
            with open(self.schema_file, "r", encoding="utf-8") as f:
                content = f.read()
        except Exception as exc:
            logger.error(f"读取百科字典失败: {exc}")
            return extracted_data

        extracted_data.extend(self._parse_domain_blocks(content))
        extracted_data.extend(self._extract_common_metrics(content, extracted_data))
        logger.info(f"✅ 百科语义捕获完成: 共激活 {len(extracted_data)} 个审计知识锚点。")
        return extracted_data

    def _build_seed_items(self) -> List[Dict[str, Any]]:
        """构造内置核心审计语义种子条目。"""
        items: List[Dict[str, Any]] = []
        for seed in _CORE_SEMANTIC_SEEDS:
            full_text = f"表 {seed['table']} 的字段 {seed['column']} 核心含义是 {seed['desc']}"
            items.append({**seed, "type": "Core", "full_text": full_text})
        return items

    def _parse_domain_blocks(self, content: str) -> List[Dict[str, Any]]:
        """按 Domain 分块并解析其中所有表语义定义。"""
        items: List[Dict[str, Any]] = []
        for dom_block in re.split(r"## 📂 ", content)[1:]:
            domain_name_match = re.search(r"^(.*?)\n", dom_block)
            domain_name = domain_name_match.group(1).strip() if domain_name_match else "未知域"
            for block in re.split(r"### ", dom_block)[1:]:
                items.extend(self._parse_table_block(domain_name, block))
        return items

    def _parse_table_block(self, domain_name: str, block: str) -> List[Dict[str, Any]]:
        """解析单张物理表的 Markdown 表格及列表字段定义。"""
        title_line = block.split("\n")[0]
        table_match = re.search(r"(fqz_[^\s-]+)", title_line)
        if not table_match:
            return []
        table_name = table_match.group(1)
        table_desc = title_line.replace(table_name, "").strip(" .-\t")
        summary_match = re.search(r"【业务价值】：(.*?)\n", block)
        table_summary = summary_match.group(1) if summary_match else table_desc

        items: List[Dict[str, Any]] = []
        rows = re.findall(
            r"\|\s*`?([^`\|]+?)`?\s*\|\s*([^\|]+?)\s*\|\s*([^\|]+?)\s*\|\s*([^\|]*?)\s*\|",
            block,
        )
        for row in rows:
            col = row[0].strip()
            if col in ["物理字段", "字段名", ":---"]:
                continue
            desc = row[1].strip() if len(row) > 1 else "业务字段"
            dtype = row[2].strip() if len(row) > 2 else "String"
            meaning = row[3].strip() if len(row) > 3 else ""
            items.append(self._make_semantic_item(domain_name, table_name, table_summary, col, desc, meaning, dtype))

        for col, desc in re.findall(r"-\s*\*\*`?([^`\s\*]+)`?\*\*[:：]\s*(.*?)\n", block):
            items.append(self._make_semantic_item(domain_name, table_name, table_summary, col, desc, "列表定义"))
        return items

    def _extract_common_metrics(
        self, content: str, extracted_data: List[Dict[str, Any]]
    ) -> List[Dict[str, Any]]:
        """为 CGZHAN 域物理表注入全局通用业务指标字典。"""
        common_metrics_match = re.search(r"## 🏛️ 通用业务指标字典 (.*?)\n(.*?)\n##", content, re.DOTALL)
        if not common_metrics_match:
            return []
        metrics = re.findall(r"-\s*\*\*`?([^`\s\*]+)`?\*\*[:：]\s*(.*?)\n", common_metrics_match.group(2))
        b_tables = {
            item["table"]
            for item in extracted_data
            if item.get("domain") == "CGZHAN - Production Stats"
        }
        return [
            self._make_semantic_item("General", t_name, "通用统计维度", col, desc, "继承自全局字典")
            for t_name in b_tables
            for col, desc in metrics
        ]

    def _make_semantic_item(
        self, domain: str, table: str, summary: str, col: str, desc: str, meaning: str, dtype: str = "String"
    ) -> Dict[str, Any]:
        region_match = re.search(r"\[(.*?)\]", desc)
        region = region_match.group(1) if region_match else "GLOBAL"
        full_text = f"[{domain}] [{region}] 表 {table} ({summary}) 的字段 {col} (类型: {dtype}) 含义是 {desc}。审计价值 {meaning}"
        return {
            "domain": domain,
            "table": table,
            "column": col,
            "region": region,
            "type": dtype,
            "desc": f"{desc} {meaning}",
            "full_text": full_text,
        }


class SemanticHydeGenerator:
    """HyDE (Hypothetical Document Embeddings) 假设性审计业务描述生成器"""

    @staticmethod
    async def generate_hyde_context(query: str, config: Any = None) -> str:
        """[V175.0] HyDE 核心：生成假设性审计上下文。"""
        if not query or not query.strip():
            return ""

        from app.core.llm_provider import llm_provider

        hyde_prompt = [
            (
                "system",
                "你是一位资深的医保审计专家。请针对用户的问题，生成一段专业的审计口径描述。内容应包含可能涉及的物理指标（如金额、天数、频次）和逻辑特征，字数在 100 字以内。",
            ),
            ("human", f"审计任务：{query}"),
        ]

        try:
            response = await llm_provider.chat(
                role="planner_light",
                messages=hyde_prompt,
                config=config,
            )
            return str(getattr(response, "content", "") or "")
        except Exception as exc:
            logger.warning(f"HyDE 生成失败: {exc}，安全降级")
            return ""


class SemanticPromptFormatter:
    """将语义检索到的字段及元数据格式化为带有防御性 Cast 建议的 Prompt 注入文本"""

    @staticmethod
    def format_for_prompt(items: List[Dict[str, Any]]) -> str:
        """将检索结果格式化为带有防御性 Cast 建议的 Markdown 表格"""
        if not items:
            return "暂未检索到相关物理字段。"

        lines = [
            "| 表名 | 字段名 | 物理类型 | 语义/审计价值 | 核心编写建议 |",
            "| :--- | :--- | :--- | :--- | :--- |",
        ]
        for it in items:
            dtype = it.get("type", "String")
            suggestion = "直接使用"
            col_lower = str(it.get("column", "")).lower()

            if "string" in dtype.lower():
                if any(x in col_lower for x in ["amt", "fee", "pay", "days", "count", "age"]):
                    suggestion = f"String 数值，必须使用 toInt32OrZero({it['column']}) 或 toFloat64OrZero()"
                elif "date" in col_lower or "time" in col_lower:
                    suggestion = f"String 日期，必须使用 toDate({it['column']}) 或 toDateTime()"

            table = it.get("table", "")
            column = it.get("column", "")
            desc = it.get("desc", "")
            lines.append(f"| {table} | {column} | {dtype} | {desc} | {suggestion} |")

        return "\n".join(lines)

# [V66.2] 物理常驻：模块级嵌入模型单例，消除重复加载开销
_GLOBAL_EMBEDDING_MODEL = None


def get_embedding_model():
    """获取模块级常驻嵌入模型单例"""
    global _GLOBAL_EMBEDDING_MODEL
    if _GLOBAL_EMBEDDING_MODEL is None:
        try:
            import torch
            torch.set_num_threads(2)
            from sentence_transformers import SentenceTransformer
            os.environ["HF_ENDPOINT"] = os.getenv("HF_ENDPOINT", "https://hf-mirror.com")
            logger.info(">>> [语义层] 正在加载嵌入模型...")
            _GLOBAL_EMBEDDING_MODEL = SentenceTransformer("paraphrase-multilingual-MiniLM-L12-v2", device="cpu")
        except Exception as e:
            logger.warning(f"⚠️ [语义层] 嵌入模型加载异常 (跳过向量检索降级为纯场景规则): {e}")
            return None
        except BaseException as e:
            logger.warning(f"⚠️ [语义层] 嵌入模型严重异常 (内存受限降级): {e}")
            return None
    return _GLOBAL_EMBEDDING_MODEL


class _MetadataExtractor(SemanticEncyclopediaParser):
    """向后兼容别名：从百科文档中提取字段语义元数据的基类"""
    pass


class SemanticRetriever(_MetadataExtractor):
    """
    [Deep Module / Facade] 医保全域语义向量检索门面。
    聚合了百科解析、HyDE 假设性推理、FAISS 向量检索及防踩坑提示注入。
    """

    def __init__(self, data_dir: str = "data/semantic_index", schema_file: Optional[str] = None):
        super().__init__(schema_file=schema_file)
        self.data_dir = data_dir
        self.index = None
        self.column_metadata: List[Dict[str, Any]] = []
        os.makedirs(self.data_dir, exist_ok=True)

    def _get_model(self):
        return get_embedding_model()

    def build_index(self):
        """构建向量索引容器并持久化"""
        import faiss

        index_path = os.path.join(self.data_dir, "vector.index")
        meta_path = os.path.join(self.data_dir, "metadata.json")

        # 优先从磁盘加载缓存索引
        if os.path.exists(index_path) and os.path.exists(meta_path):
            try:
                self.index = faiss.read_index(index_path)
                with open(meta_path, "r", encoding="utf-8") as f:
                    self.column_metadata = json.load(f)
                logger.info(f"✅ [语义层] 已从磁盘加载缓存索引 (字段数 {len(self.column_metadata)})")
                return
            except Exception as e:
                logger.warning(f"加载缓存索引失败: {e}，正在重新构建...")

        # 1. 提取元数据
        if not self.column_metadata:
            self.column_metadata = self.extract_metadata()

        # 2. 准备向量
        model = self._get_model()
        if model is None:
            logger.warning("⚠️ [语义层] 嵌入模型不可用，跳过向量索引构建")
            return

        texts = [item["full_text"] for item in self.column_metadata]
        logger.info(f">>> [语义层] 正在对 {len(texts)} 个字段进行向量编码...")
        embeddings = model.encode(texts, show_progress_bar=True)

        # 3. 建立 FAISS 索引
        dimension = embeddings.shape[1]
        self.index = faiss.IndexFlatIP(dimension)
        faiss.normalize_L2(embeddings)
        self.index.add(embeddings.astype("float32"))

        # 4. 持久化到磁盘
        try:
            faiss.write_index(self.index, index_path)
            tmp_path = f"{meta_path}.tmp.{os.getpid()}"
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump(self.column_metadata, f, ensure_ascii=False)
            os.replace(tmp_path, meta_path)
            logger.info("✅ [语义层] 索引已成功持久化至磁盘")
        except Exception as e:
            logger.error(f"持久化索引失败: {e}")

        logger.success(f"✅ 语义索引构建成功 | 维度: {dimension}")

    async def _generate_hyde_context(self, query: str, config: Any = None) -> str:
        """HyDE 假设性审计上下文生成委托"""
        return await SemanticHydeGenerator.generate_hyde_context(query, config=config)

    async def get_relevant_columns(self, queries: list, k: int = 10, config: Any = None) -> List[Dict[str, Any]]:
        """执行语义搜索 [HyDE 增强检索 + 极速旁路]"""
        if not queries:
            return []

        user_query = " ".join(queries)

        # 极速旁路 (Bypass)：针对高频关键词直接返回核心维度，跳过 Embedding 加载
        FAST_KEYWORDS = {
            "医院": ["org_name", "org_id"],
            "费用": ["medfee_sumamt", "fund_pay_sumamt"],
            "天数": ["ipt_days", "stay_days"],
            "排名": ["org_name", "medfee_sumamt"],
            "年度": ["year", "setl_time"],
        }

        bypass_results = []
        if any(kw in user_query for kw in FAST_KEYWORDS):
            logger.info(">>> [⚡ HYPER-FAST] 检测到高频关键词，正在旁路向量检索以节省启动耗时...")
            for kw, cols in FAST_KEYWORDS.items():
                if kw in user_query:
                    for c in cols:
                        item = next((m for m in self.column_metadata if m["column"] == c), None)
                        if item:
                            bypass_results.append(item)

            if bypass_results:
                return bypass_results[:k]

        # 开启 HyDE 增强检索
        if self.index is None:
            self.build_index()

        if self.index is None or self._get_model() is None:
            logger.warning("⚠️ [语义层] 向量索引未就绪，降级为规则匹配")
            return bypass_results[:k]

        logger.info(f">>> [语义层] 正在启动 HyDE 增强推理: '{user_query[:30]}'")
        hyde_context = await self._generate_hyde_context(user_query, config)

        # 混合检索：原始问题 + 专家级上下文
        combined_query = f"{user_query} {hyde_context}"
        logger.info(f">>> [语义层] HyDE 推理结果: {hyde_context[:60]}...")
        logger.info(f">>> [语义层] 执行向量检索 '{combined_query[:50]}...'")

        import faiss

        # 1. 编码查询
        query_embedding = self._get_model().encode([combined_query])
        faiss.normalize_L2(query_embedding)

        # 2. 检索
        _, indices = self.index.search(query_embedding.astype("float32"), k)

        # 3. 过滤并返回结果
        results = []
        for idx in indices[0]:
            if idx < len(self.column_metadata):
                item = self.column_metadata[idx]
                results.append(item)

        return results

    def get_avoidance_guides(self, query_text: str) -> str:
        """获取避坑指南注入文本"""
        mapper = MetadataMappingLayer()
        return mapper.detect(query_text)

    def format_for_prompt(self, items: List[Dict[str, Any]]) -> str:
        """将检索结果格式化为带有防御性 Cast 建议的 Prompt 注入文本"""
        return SemanticPromptFormatter.format_for_prompt(items)


# 模块级单例 (向后兼容)
semantic_retriever = SemanticRetriever()
