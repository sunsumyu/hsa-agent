"""
app/core/memory/rag_utils.py
===========================
[V4.6] 企业级 RAG 核心算法库
支持标题路径感知分割与 CJK Token 精准估算
"""

import asyncio
import re
import time
from typing import Any, Dict, List, Optional
from loguru import logger

# 重新导出纯文本算法深模块，保持 100% 向后兼容
from app.core.memory.markdown_chunker import (
    split_paragraphs_with_headings,
    chunk_paragraphs,
    preprocess_markdown_for_embedding,
    approx_token_len,
)

_MQE_PREFIX_RE = re.compile(r"^(?:查询\s*\d+\s*[:：]|Query\s*\d+\s*[:：]|\d+\s*[.、:：])\s*", re.IGNORECASE)
_MQE_MAX_TOKENS = 128
_HYDE_MAX_TOKENS = 200


def _clean_mqe_line(line: str) -> str:
    return _MQE_PREFIX_RE.sub("", line.strip("-• \t")).strip()


async def generate_mqe_queries(
    query: str,
    n: int = 3,
    *,
    timeout: float = 8.0,
    config: Optional[Any] = None,
    state: Optional[Dict[str, Any]] = None,
) -> List[str]:
    """
    [V4.6] MQE：生成多样化的审计查询扩展
    """
    from app.core.llm_provider import llm_provider
    t0 = time.perf_counter()
    try:
        prompt = [
            ("system", f"你是一位医保审计专家。请针对用户的原始查询，生成 {n} 个语义等价但表述不同的专业审计查询。要求：使用中文，每条不超过 25 字，涵盖可能的业务别名；每行只输出一条纯查询文本，不要编号、前缀或解释。"),
            ("human", f"原始查询：{query}"),
        ]
        response = await asyncio.wait_for(
            llm_provider.chat(
                role="planner_light",
                messages=prompt,
                max_tokens=_MQE_MAX_TOKENS,
                config=config,
                state=state,
            ),
            timeout=timeout,
        )
        text = str(response.content)
        lines = [_clean_mqe_line(ln) for ln in text.splitlines()]
        result = [ln for ln in lines if ln][:n]
        logger.info(f"🔎 [MQE] LLM 扩展完成 | 耗时={(time.perf_counter() - t0) * 1000:.0f}ms | 生成={len(result)}/{n} 条")
        return result
    except asyncio.TimeoutError:
        logger.warning(f"MQE 扩展超时 ({timeout}s, 实际耗时={(time.perf_counter() - t0) * 1000:.0f}ms)，降级跳过")
        return []
    except Exception as e:
        logger.warning(f"MQE 扩展失败 (耗时={(time.perf_counter() - t0) * 1000:.0f}ms): {e}")
        return []


async def generate_hyde_document(
    query: str,
    *,
    timeout: float = 8.0,
    config: Optional[Any] = None,
    state: Optional[Dict[str, Any]] = None,
) -> Optional[str]:
    """
    [V4.6] HyDE：生成假设性审计证据段落
    """
    from app.core.llm_provider import llm_provider
    t0 = time.perf_counter()
    try:
        prompt = [
            ("system", "根据用户提出的审计问题，直接写一段不超过 100 字的高密度违规事实描述或政策条文核心句（只包含关键术语，不要分析过程、不要标题或解释），用于向量检索。"),
            ("human", f"问题：{query}"),
        ]
        response = await asyncio.wait_for(
            llm_provider.chat(
                role="planner_light",
                messages=prompt,
                max_tokens=_HYDE_MAX_TOKENS,
                config=config,
                state=state,
            ),
            timeout=timeout,
        )
        content = str(response.content)
        logger.info(f"🧠 [HyDE] LLM 生成完成 | 耗时={(time.perf_counter() - t0) * 1000:.0f}ms | 长度={len(content)} 字")
        return content
    except asyncio.TimeoutError:
        logger.warning(f"HyDE 生成超时 ({timeout}s, 实际耗时={(time.perf_counter() - t0) * 1000:.0f}ms)，降级跳过")
        return None
    except Exception as e:
        logger.warning(f"HyDE 生成失败 (耗时={(time.perf_counter() - t0) * 1000:.0f}ms): {e}")
        return None


async def extract_legal_search_intents(
    query: str,
    max_intents: int = 2,
    *,
    timeout: float = 3.5,
    config: Optional[Any] = None,
    state: Optional[Dict[str, Any]] = None,
) -> List[str]:
    """低分自救：从口语化长案情中剥离生活干扰词，抽取规范法律关系与争议焦点检索词。"""
    from app.core.llm_provider import llm_provider

    t0 = time.perf_counter()
    try:
        prompt = [
            (
                "system",
                "你是资深中国法律检索专家。当原始提问过于口语化或带有生活干扰词时，请剥离无关生活细节，严格输出 2 行：\n"
                "第1行：核心法律关系与检索关键词（如“民间借贷 转账凭证 抗辩 举证责任”）；\n"
                "第2行：一句模仿中国法律/司法解释正文的拟真核心条文句（如“原告仅依据金融机构转账凭证提起民间借贷诉讼，被告抗辩系其他债务的，应当提供证据证明。”，不超过 60 字）。\n"
                "不要编号、不要解释。",
            ),
            ("human", f"原始提问：{query}"),
        ]
        response = await asyncio.wait_for(
            llm_provider.chat(
                role="planner_light",
                messages=prompt,
                max_tokens=150,
                config=config,
                state=state,
            ),
            timeout=timeout,
        )
        lines = [_clean_mqe_line(ln) for ln in str(response.content).splitlines()]
        result = [ln for ln in lines if ln][:max_intents]
        logger.info(
            f"⚖️ [LegalIntent] 低分要素抽取完成 | 耗时={(time.perf_counter() - t0) * 1000:.0f}ms | 生成={len(result)} 条"
        )
        return result
    except Exception as e:
        logger.warning(f"⚖️ [LegalIntent] 要素抽取降级跳过 (耗时={(time.perf_counter() - t0) * 1000:.0f}ms): {e}")
        return []
