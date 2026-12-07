"""
app/core/utils.py
=================
[V163.0] 鲁棒性解析器 (Robust Parser)

为工业级 Agent 提供高鲁棒性的参数解析与容错自愈能力。
"""

import re
import json
from typing import Dict, Any, Union
from loguru import logger

_SQL_PREFIX_RE = re.compile(r"^\s*(?:SELECT|WITH|SHOW|DESC|DESCRIBE|EXPLAIN)\b", re.IGNORECASE)


def smart_parse_tool_params(raw_input: Any) -> Dict[str, Any]:
    """
    智能参数解析：将 LLM 产生的输入转换为标准字典。
    按确定性结构优先级识别：dict → 纯 SQL → JSON / Markdown-JSON → key=value。
    """
    if isinstance(raw_input, dict):
        return raw_input

    text = str(raw_input).strip()
    if not text:
        return {"input": "", "raw": ""}

    # 1. 已是合法 SQL 语句时直接封装，避免误触发 JSON/KV 解析
    if _SQL_PREFIX_RE.match(text):
        return {"sql": text}

    # 2. 尝试标准 JSON 解析（仅当呈 JSON 或代码块形态时）
    if text.startswith("{") or "```" in text:
        try:
            json_str = text
            if "```json" in text:
                match = re.search(r"```json\s*(.*?)\s*```", text, re.DOTALL)
                if match:
                    json_str = match.group(1)
            elif "```" in text:
                match = re.search(r"```\s*(.*?)\s*```", text, re.DOTALL)
                if match:
                    json_str = match.group(1)

            parsed = json.loads(json_str)
            if isinstance(parsed, dict):
                return parsed
        except Exception as exc:
            logger.debug(f"[RobustParser] JSON params parse fallback: {exc}")

    # 3. 尝试 Key-Value 格式解析（格式: sql=..., db_type=clickhouse）
    if "=" in text and ("," in text or len(text) < 500):
        try:
            pairs = {}
            for part in text.split(","):
                if "=" in part:
                    k, v = part.split("=", 1)
                    pairs[k.strip()] = v.strip()
            if pairs:
                logger.warning("🔧 [RobustParser] 检测到 KV 格式参数，正在执行降级解析")
                return pairs
        except Exception as exc:
            logger.debug(f"[RobustParser] KV params parse skipped: {exc}")

    # 4. 兜底：文本中包含 SELECT ... FROM
    if "SELECT" in text.upper() and "FROM" in text.upper():
        return {"sql": text}

    return {"input": text, "raw": text}
