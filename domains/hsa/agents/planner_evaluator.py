"""
app/agents/planner_evaluator.py
=================================
[SPEC-227 / Matt Pocock Deep Module] 规划器动作缓存仲裁与响应解析深模块 (Planner Evaluator)

核心职责：
1. 经验缓存仲裁与脏数据物理淘汰：
   - 校验缓存版本指纹一致性；
   - 刚性业务契约：全量排查任务绝不采纳带 LIMIT 的抽样历史 SQL，就地执行物理淘汰；
   - 命中时生成包含标准证据链的只读字典。
2. 规划器 LLM 输出高保真解析：
   - 纯函数解析 Markdown 规划文本（支持 ### METHODOLOGY 与 ### TASKS 章节），分离方法论与任务清单；
   - 兼容纯列表兜底，自动过滤清洗无序与有序标号。
"""

from __future__ import annotations
import os
import re
from typing import Any, Dict, List, Optional, Tuple
from loguru import logger


_CENSUS_KEYWORDS = ("排查", "全量", "全市", "字典", "名录", "普查", "层级", "全部")


def evaluate_action_cache(
    user_input: str,
    target_prompt_ver: str = "2.0",
    target_schema_hash: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """
    检查并仲裁语义动作缓存。若命中且符合版本、Schema 指纹与业务/安全契约，返回规划字典；否则返回 None。
    """
    disable_cache = os.getenv("DISABLE_AUDIT_CACHE", "false").lower() == "true"
    if disable_cache or not user_input:
        return None

    from app.core.memory.consolidation_guard import validate_sql_for_consolidation
    from app.core.memory.semantic_memory import action_cache_manager
    from app.core.registry.schema_registry import schema_registry

    candidate = action_cache_manager.search(user_input)
    if not candidate:
        return None

    # 1. 检查版本与 Schema 指纹
    cached_prompt_ver = candidate.get("prompt_version")
    if cached_prompt_ver != target_prompt_ver:
        logger.info(f"🔄 [PlannerEvaluator] 缓存版本陈旧 ({cached_prompt_ver} != {target_prompt_ver})，跳过缓存")
        return None

    cached_schema_hash = candidate.get("schema_hash")
    expected_schema_hash = target_schema_hash or schema_registry.get_schema_hash()
    if cached_schema_hash and cached_schema_hash != expected_schema_hash:
        logger.warning(
            f"🔄 [PlannerEvaluator] Schema 指纹已变更 ({cached_schema_hash} != {expected_schema_hash})，淘汰旧缓存"
        )
        action_cache_manager.evict(candidate.get("question", user_input))
        return None

    # 2. 检查运行时业务契约与 SQL 安全复用门禁
    cached_sql = str(candidate.get("sql", "") or "")
    sql_upper = cached_sql.upper()
    if any(kw in user_input for kw in _CENSUS_KEYWORDS) and "LIMIT" in sql_upper:
        logger.warning(f"⚠️ [PlannerEvaluator] 全量排查任务拒绝带 LIMIT 的脏缓存，执行物理淘汰: {cached_sql[:50]}")
        action_cache_manager.evict(candidate.get("question", user_input))
        return None

    sql_ok, guard_reason = validate_sql_for_consolidation(cached_sql)
    if not sql_ok:
        logger.warning(f"⚠️ [PlannerEvaluator] 缓存 SQL 未通过复用门禁 ({guard_reason})，执行物理淘汰")
        action_cache_manager.evict(candidate.get("question", user_input))
        return None

    logger.success("⚡ [PlannerEvaluator] 契约与指纹校验通过，命中动作链缓存")
    return {
        "tasks": candidate.get("tasks", ["执行已验证的精准 SQL"]),
        "methodology": candidate.get("methodology", "基于历史成功经验的快速路径"),
        "sql_query": candidate.get("sql"),
        "sql_history": [candidate.get("sql")] if candidate.get("sql") else [],
        "cache_hit": True,
        "messages": [],
    }


_SQL_FUNC_CALL_RE = re.compile(
    r"\b(SUM|COUNT|AVG|MAX|MIN)\s*\(\s*(?:DISTINCT\s+)?([a-zA-Z0-9_.*]+)\s*\)",
    re.IGNORECASE,
)
_BACKTICK_IDENT_RE = re.compile(r"`([a-zA-Z][a-zA-Z0-9_]*)`")
_RAW_TABLE_RE = re.compile(r"\bfqz_[a-zA-Z0-9_]+\b", re.IGNORECASE)
_SQL_CLAUSE_RE = re.compile(
    r"\b(?:GROUP\s+BY|ORDER\s+BY|SELECT|FROM|WHERE|HAVING|LIMIT\s+\d+|DESC|ASC)\b",
    re.IGNORECASE,
)
_FUNC_CN = {"SUM": "合计", "COUNT": "计数", "AVG": "均值", "MAX": "最大值", "MIN": "最小值"}


def sanitize_methodology_for_business(methodology: str) -> str:
    """将面向 Coder 的技术方法论确定性净化为面向业务人员的纯中文口径说明。"""
    text = str(methodology or "").strip()
    if not text:
        return ""

    from domains.hsa.reporting.business_column_mapper import map_column_label, map_table_label

    def _replace_func(match: re.Match) -> str:
        fn = _FUNC_CN.get(match.group(1).upper(), "统计")
        arg = match.group(2).strip()
        if arg == "*":
            return "记录数"
        return f"{map_column_label(arg)}（{fn}）"

    text = _SQL_FUNC_CALL_RE.sub(_replace_func, text)
    text = _RAW_TABLE_RE.sub(lambda m: map_table_label(m.group(0)), text)
    text = _BACKTICK_IDENT_RE.sub(lambda m: map_column_label(m.group(1)), text)
    text = _SQL_CLAUSE_RE.sub("", text)
    text = re.sub(r"\s{2,}", " ", text).strip()
    return text


def parse_planner_dual_response(content: str) -> Tuple[str, str, List[str]]:
    """
    解析规划器响应，返回双态产物 (business_scope, methodology, tasks)：
    - business_scope 供报告第二章面向普通用户展示；
    - methodology 供下游 Coder/校验门禁使用；
    - 若响应未显式包含 ### BUSINESS_SCOPE，则自动将 methodology 净化为 business_scope。
    """
    clean_content = str(content or "").strip()
    if not clean_content:
        return "", "", []

    business_scope = ""
    methodology = ""
    tasks: List[str] = []
    _PREFIX_RE = re.compile(r"^(?:[\-\*]|\d+[\.\、\)])\s*")

    section_pattern = re.compile(r"###\s+(BUSINESS_SCOPE|METHODOLOGY|TASKS)\b", re.IGNORECASE)
    matches = list(section_pattern.finditer(clean_content))

    if matches:
        sections: Dict[str, str] = {}
        for idx, match in enumerate(matches):
            sec_name = match.group(1).upper()
            start = match.end()
            end = matches[idx + 1].start() if idx + 1 < len(matches) else len(clean_content)
            sections[sec_name] = clean_content[start:end].strip()

        business_scope = sections.get("BUSINESS_SCOPE", "")
        methodology = sections.get("METHODOLOGY", "")
        task_part = sections.get("TASKS", "")
        if task_part:
            tasks = [
                _PREFIX_RE.sub("", line).strip()
                for line in task_part.split("\n")
                if line.strip().startswith(("-", "*")) or re.match(r"^\d+[\.\、\)]", line.strip())
            ]
    else:
        tasks = [
            _PREFIX_RE.sub("", line).strip()
            for line in clean_content.split("\n")
            if line.strip().startswith(("-", "*")) or re.match(r"^\d+[\.\、\)]", line.strip())
        ]

    tasks = [t for t in tasks if t]
    resolved_scope = sanitize_methodology_for_business(business_scope or methodology)
    return resolved_scope, methodology, tasks


def parse_planner_response(content: str) -> Tuple[str, List[str]]:
    """
    纯函数解析大模型生成的规划内容，提取 (methodology, tasks)。
    """
    _, methodology, tasks = parse_planner_dual_response(content)
    return methodology, tasks
