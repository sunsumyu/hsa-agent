"""
app/core/tool_engine/tool_evidence_extractor.py
=====================================
[V230.0 / Matt Pocock Deep Module] 工具执行结果与审计证据提取器 (Tool Evidence Extractor)

核心职责：
1. 工具执行响应反序列化与异常状态提取
2. 结构化截断与首行宏观保全 (truncate_evidence_data)
3. 仲裁主线核心审计 SQL (resolve_core_audit_sql)
4. 证据链多轮 Append-Only 累加保全
5. 委托 intent_coverage_guard 拦下「答非所问」的统计基线/中间结果，不采纳为最终证据
"""

from __future__ import annotations

import ast
import hashlib
import json
import re
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence, Set, Tuple
from loguru import logger
from langchain_core.messages import ToolMessage

from app.core.guardrails.intent_coverage_guard import (
    MAX_INTENT_DEFERRALS_PER_TURN,
    can_defer_evidence,
    detect_unanswered_intent,
    get_evidence_deferral,
    next_deferral_state,
)
from app.core.rag.citation_ledger import merge_citation_ledgers, parse_citations_from_tool_output
from app.skills.security.probe_guard import is_probe_query
from app.data.raw_data_sanitizer import RawDataSanitizer

_METRIC_KEYWORDS = ("SUM(", "AVG(", "MEDFEE", "TOTAL", "AMT", "FEE", "ROUND(SUM")


def resolve_core_audit_sql(accumulated_sql_history: Sequence[str]) -> str:
    """从历史 SQL 序列中仲裁出主线审计 SQL（度量查询 > 非探针查询 > 末条保底）。"""
    if not accumulated_sql_history:
        return ""
    audit_queries = [sql for sql in accumulated_sql_history if not is_probe_query(sql)]
    if not audit_queries:
        return accumulated_sql_history[-1]
    metric_queries = [s for s in audit_queries if any(m in s.upper() for m in _METRIC_KEYWORDS)]
    return metric_queries[-1] if metric_queries else audit_queries[-1]


def truncate_evidence_data(data: Any, max_chars: int = 12000) -> str:
    """截断超长数据集防止上下文溢出，结构化数据保持 JSON 语法完整并保全首行宏观汇总。"""
    if isinstance(data, list):
        total_items = len(data)
        sampled = []
        current_chars = 2
        for item in data:
            item_str = json.dumps(item, ensure_ascii=False, default=str)
            if current_chars + len(item_str) > max_chars and sampled:
                break
            sampled.append(item)
            current_chars += len(item_str) + 2

        if len(sampled) < total_items:
            logger.warning(
                f"🚨 [State Safeguard] 结果集过大 ({total_items} 条)，结构化保留前 {len(sampled)} 条记录并保全宏观汇总。"
            )
            total_amt = 0.0
            for item in data:
                if isinstance(item, dict):
                    for k, v in item.items():
                        if any(ak in k.lower() for ak in ["amt", "fee", "price", "sum", "金额"]):
                            try:
                                total_amt += float(v or 0)
                                break
                            except (ValueError, TypeError) as exc:
                                logger.debug(f"[EvidenceTruncation] numeric amount skipped: {exc}")
            meta_row = {
                "total_records": total_items,
                "total_amount": round(total_amt, 2) if total_amt > 0 else None,
                "is_truncated": True,
            }
            sampled.insert(0, meta_row)
        return json.dumps(sampled, ensure_ascii=False, default=str)
    if isinstance(data, dict):
        return json.dumps(data, ensure_ascii=False, default=str)

    data_str = str(data)
    if len(data_str) > max_chars:
        logger.warning(f"🚨 [State Safeguard] 结果集过大 ({len(data_str)} chars)，自动截断至 {max_chars} chars。")
        return (
            data_str[:max_chars]
            + f"... \n\n[WARNING: Data truncated due to excessive length. Original length: {len(data_str)} chars]"
        )
    return data_str


@dataclass
class ProcessedToolResults:
    """工具处理结果领域对象"""
    tool_msgs: List[ToolMessage]
    raw_data: str
    sql_query: str
    sql_history: List[str]
    methodology: str
    execution_trace: List[str]
    has_error: bool
    error_msg: str
    is_infra_error: bool = False
    evidence_row_count: int = 0
    structured_totals: Optional[Dict[str, Any]] = None
    retrieved_citations: List[Dict[str, Any]] = field(default_factory=list)
    # 本轮有结果集因「答非所问」被推迟采纳时为 {count, missing, hint}，否则为 None
    evidence_deferral: Optional[Dict[str, Any]] = None
    # 推迟预算耗尽后仍未覆盖提问要素的列表（空列表表示已覆盖或无法判定）
    unresolved_intent_facets: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        """向后兼容字典接口供 LangGraph State 使用"""
        return {
            "tool_msgs": self.tool_msgs,
            "raw_data": self.raw_data,
            "evidence_row_count": self.evidence_row_count,
            "structured_totals": self.structured_totals,
            "sql_query": self.sql_query,
            "sql_history": self.sql_history,
            "methodology": self.methodology,
            "execution_trace": self.execution_trace,
            "has_error": self.has_error,
            "error_msg": self.error_msg,
            "is_infra_error": self.is_infra_error,
            "retrieved_citations": self.retrieved_citations,
            "evidence_deferral": self.evidence_deferral,
            "unresolved_intent_facets": self.unresolved_intent_facets,
        }

    def __getitem__(self, item: str) -> Any:
        return getattr(self, item)

    def get(self, item: str, default: Any = None) -> Any:
        return getattr(self, item, default)


def _harvest_citations(
    results: List[Tuple[Dict[str, Any], Any]],
    existing_citations: Optional[List[Dict[str, Any]]],
) -> List[Dict[str, Any]]:
    """Harvest structured RAG/law citations from tool outputs without resetting existing ledger."""
    ledger: List[Dict[str, Any]] = list(existing_citations or [])
    for t_call, res in results:
        parsed = parse_citations_from_tool_output(str(t_call.get("name", "")), str(res))
        if parsed:
            ledger = merge_citation_ledgers(ledger, [rec.model_dump(mode="json") for rec in parsed])
    return ledger


def _parse_tool_payload(res: Any) -> Any:
    if not (isinstance(res, str) and res.strip().startswith("{")):
        return res
    try:
        return json.loads(res)
    except (json.JSONDecodeError, ValueError, TypeError) as json_exc:
        try:
            return ast.literal_eval(res)
        except (ValueError, SyntaxError, TypeError) as ast_exc:
            logger.debug(f"[ToolEvidenceExtractor] Payload parse fallback skipped: json={json_exc}, ast={ast_exc}")
            return res


def _extract_non_probe_data(
    parsed_res: Dict[str, Any],
    truncate_fn: Callable[[Any], str],
    warn_on_empty: bool = False,
) -> Optional[str]:
    sql_logic = parsed_res.get("sql_logic", "")
    if sql_logic and is_probe_query(sql_logic):
        if warn_on_empty:
            logger.info(f"🔮 [EVIDENCE] Skipped probe query data extraction: {sql_logic[:80]}...")
        return None
    for data_field in ("data", "records_sample", "raw_evidence"):
        if parsed_res.get(data_field):
            return truncate_fn(parsed_res[data_field])
    if warn_on_empty and parsed_res.get("status") == "SUCCESS":
        logger.warning(f"🔮 [EVIDENCE] SUCCESS status but no data fields! Keys: {list(parsed_res.keys())}")
    return None


def _merge_append_only_raw_data(existing_raw: str, raw_data_list: List[str]) -> Tuple[str, bool, str]:
    new_chunk = "\n---\n".join(raw_data_list) if raw_data_list else ""
    if existing_raw and new_chunk:
        if new_chunk.strip() not in existing_raw:
            return f"{existing_raw}\n---\n{new_chunk}", True, new_chunk
        return existing_raw, False, new_chunk
    if new_chunk:
        return new_chunk, True, new_chunk
    return existing_raw, False, new_chunk


# 仅 SQL 形态的结果集参与「结果列 vs 提问诉求」判定；Cypher 等其他 tool 的 sql_logic 不参与
_SQL_LIKE_RE = re.compile(r"^\s*\(?\s*(SELECT|WITH)\b", re.IGNORECASE)


def _resolve_intent_question(state: Dict[str, Any]) -> str:
    """合并本轮消解后的命题与原始提问：任一版本提出的输出诉求都需被结果集覆盖。"""
    from app.core.sql_evidence_resolver import resolve_user_query

    original = str((state.get("metadata") or {}).get("user_question") or "")
    return f"{resolve_user_query(state, max_chars=1000)} {original}".strip()


def _detect_unanswered_facets(parsed_res: Dict[str, Any], question: str) -> Tuple[str, ...]:
    """判定成功返回的非探针 SQL 结果集是否回答了提问；仅对结构化行数据生效。"""
    if not question or parsed_res.get("status") == "ERROR":
        return ()
    sql_logic = str(parsed_res.get("sql_logic") or "")
    if not _SQL_LIKE_RE.match(sql_logic) or is_probe_query(sql_logic):
        return ()
    for data_field in ("data", "records_sample", "raw_evidence"):
        rows = parsed_res.get(data_field)
        if rows and isinstance(rows, list):
            return detect_unanswered_intent(question, sql_logic, rows)
    return ()


def _batch_has_error(results: List[Tuple[Dict[str, Any], Any]]) -> bool:
    """本批工具调用只要存在显式报错，就保持既有的失败处理路径不变。"""
    for _, res in results:
        parsed_res = _parse_tool_payload(res)
        if isinstance(parsed_res, dict) and parsed_res.get("status") == "ERROR":
            return True
    return False


def _merge_unique(existing: List[str], extra: Tuple[str, ...]) -> List[str]:
    """按首次出现顺序合并去重，保持提示中的要素顺序稳定。"""
    merged = list(existing)
    for item in extra:
        if item not in merged:
            merged.append(item)
    return merged


def _is_non_probe_sql(parsed_res: Dict[str, Any]) -> bool:
    sql_logic = str(parsed_res.get("sql_logic") or "")
    return bool(_SQL_LIKE_RE.match(sql_logic)) and not is_probe_query(sql_logic)


class ToolEvidenceExtractor:
    """审计证据链提取与工具结果标准化深模块"""

    def __init__(self, max_chars: int = 12000):
        self.max_chars = max_chars

    def truncate_data(self, data: Any) -> str:
        """委托至截断策略深模块"""
        return truncate_evidence_data(data, max_chars=self.max_chars)

    def _fallback_extract_raw_data(
        self,
        results: List[Tuple[Dict[str, Any], Any]],
        deferred_call_ids: Set[str],
    ) -> List[str]:
        fallback: List[str] = []
        for t_call, res in results:
            if t_call["id"] in deferred_call_ids:
                continue
            parsed_res = _parse_tool_payload(res)
            if isinstance(parsed_res, dict):
                extracted = _extract_non_probe_data(parsed_res, self.truncate_data)
                if extracted:
                    fallback.append(extracted)
        return fallback

    def process(self, results: List[Tuple[Dict[str, Any], Any]], state: Dict[str, Any]) -> ProcessedToolResults:
        """执行工具响应解析与证据链归集"""
        tool_msgs, raw_data_list, sql_logics, methodologies, tool_traces = [], [], [], [], []
        has_error, error_msg, is_infra_error = False, "", False
        structured_totals: Optional[Dict[str, Any]] = None
        question = _resolve_intent_question(state)
        batch_has_error = _batch_has_error(results)
        allow_deferral = can_defer_evidence(state) and not batch_has_error
        deferred_call_ids: Set[str] = set()
        missing_facets, accepted_missing_facets = [], []
        has_answered_sql_in_batch = False

        for t_call, res in results:
            trace_id = hashlib.sha256(f"{t_call['name']}_{time.time()}".encode()).hexdigest()[:8].upper()
            tool_msgs.append(ToolMessage(content=str(res)[:2000], tool_call_id=t_call["id"]))
            parsed_res = _parse_tool_payload(res)
            if not isinstance(parsed_res, dict):
                continue
            if "sql_logic" in parsed_res:
                sql_logics.append(parsed_res["sql_logic"])
            if "methodology" in parsed_res:
                methodologies.append(parsed_res["methodology"])
            if "trace_hint" in parsed_res:
                tool_traces.append(f"[{trace_id}] {parsed_res['trace_hint']}")
            if parsed_res.get("status") == "ERROR":
                has_error = True
                error_msg = parsed_res.get("error_message") or "Tool execution failed"
                is_infra_error = is_infra_error or bool(parsed_res.get("is_infra_error"))
            missing = _detect_unanswered_facets(parsed_res, question) if not batch_has_error else ()
            if allow_deferral and missing:
                deferred_call_ids.add(t_call["id"])
                missing_facets = _merge_unique(missing_facets, missing)
                continue
            extracted = _extract_non_probe_data(parsed_res, self.truncate_data, warn_on_empty=True)
            if extracted:
                raw_data_list.append(extracted)
                if isinstance(parsed_res.get("full_totals"), dict) and _is_non_probe_sql(parsed_res):
                    structured_totals = parsed_res["full_totals"]
                if missing:
                    accepted_missing_facets = _merge_unique(accepted_missing_facets, missing)
                elif _is_non_probe_sql(parsed_res):
                    has_answered_sql_in_batch = True

        accumulated_sql_history = state.get("sql_history", []) + sql_logics
        if not raw_data_list:
            raw_data_list = self._fallback_extract_raw_data(results, deferred_call_ids)
        evidence_deferral = None
        if deferred_call_ids:
            evidence_deferral = next_deferral_state(get_evidence_deferral(state), missing_facets)
            logger.info(
                f"🚧 [IntentCoverage] 结果集缺少提问要求的{'、'.join(missing_facets)}，"
                f"判定为统计基线/中间结果，本轮不采纳为证据 ({evidence_deferral['count']}/{MAX_INTENT_DEFERRALS_PER_TURN})"
            )
        new_raw_data, appended, new_chunk = _merge_append_only_raw_data(state.get("raw_data", ""), raw_data_list)
        carried_before = int(state.get("evidence_row_count") or 0)
        evidence_row_count = (
            carried_before + len(RawDataSanitizer.sanitize_and_parse(new_chunk))
            if (appended and new_chunk) else carried_before
        )
        unresolved_intent_facets = (
            accepted_missing_facets
            if (accepted_missing_facets and not has_answered_sql_in_batch and not state.get("raw_data"))
            else []
        )
        return ProcessedToolResults(
            tool_msgs=tool_msgs,
            raw_data=new_raw_data,
            evidence_row_count=evidence_row_count,
            structured_totals=structured_totals,
            sql_query=resolve_core_audit_sql(accumulated_sql_history),
            sql_history=accumulated_sql_history,
            methodology="\n\n".join(methodologies) if methodologies else state.get("methodology", ""),
            execution_trace=state.get("execution_trace", []) + tool_traces,
            has_error=has_error,
            error_msg=error_msg,
            is_infra_error=is_infra_error,
            retrieved_citations=_harvest_citations(results, state.get("retrieved_citations")),
            evidence_deferral=evidence_deferral,
            unresolved_intent_facets=unresolved_intent_facets,
        )


tool_evidence_extractor = ToolEvidenceExtractor()
