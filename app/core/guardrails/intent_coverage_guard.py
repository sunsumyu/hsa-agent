"""
app/core/guardrails/intent_coverage_guard.py
=============================================
[Deep Module] 结果集对提问诉求的确定性覆盖校验 (Intent Coverage Guard)。

背景：Coder 提示词允许「两阶段基线探测」——先算统计基线，再带入阈值筛查。若第一阶段
结果集被当作最终证据，路由会立即锁定出图，报告只能基于一份不含任何金额列的基线表生成
（表现为「涉及金额 ¥0.00」与被误当成条数的分位数求和）。

职责：用确定性代码 (sqlglot AST + 结果列名) 判断提问明确要求的输出要素是否出现在结果集中。
缺席即说明该结果集只是统计基线/中间结果，调用方应「不采纳并让 Coder 继续」，而非报错降级。
凡无法确定 (提问未提出诉求 / 结果为空 / SQL 解析失败 / SELECT *) 一律放行，
保证最坏情况不劣于修复前。
"""

from __future__ import annotations

import re
from collections import Counter
from typing import Any, Dict, Mapping, Optional, Sequence, Set, Tuple

from loguru import logger

# 单轮内「中间结果已推迟采纳」状态的 metadata 键；轮末由 create_turn_reset_patch 清空
EVIDENCE_DEFERRAL_KEY = "evidence_deferral"
# 推迟预算耗尽或无重试余量时仍未覆盖提问要素的 metadata 键；强制触发 Fail-Closed 受限报告
INTENT_UNRESOLVED_KEY = "intent_unresolved_facets"
# 单轮最多推迟采纳次数：超过后按现状采纳，保证最坏情况不劣于修复前
MAX_INTENT_DEFERRALS_PER_TURN = 2

_FACET_LABELS: Tuple[Tuple[str, str], ...] = (
    ("amount", "「金额」列"),
    ("person", "「参保人」主体列"),
    ("org", "「机构」主体列"),
    ("doctor", "「医生」主体列"),
    ("item", "「药品/项目」主体列"),
)

# 提问侧：「金额」作为输出诉求的措辞
_AMOUNT_ASK_RE = re.compile(r"金额|费用|基金支付|多少钱|追回|扣款")
# 「金额超过 X」是筛选条件而非输出诉求，判定前先剔除
_AMOUNT_THRESHOLD_RE = re.compile(
    r"(金额|费用)\s*(超过|高于|大于|低于|少于|小于|不足|达到|不到|不超|在|介于|以上|以下|以内|[≥≤<>=＝])"
)
_SUBJECT_FAMILY_OF = {
    "参保人": "person", "患者": "person",
    "医院": "org", "药店": "org", "机构": "org",
    "医生": "doctor", "医师": "doctor",
    "药品": "item", "项目": "item", "耗材": "item",
}
# 提问侧：明确要求输出某一主体名单的措辞（主体词紧邻「名单 / 哪些 / 前 N 名」）
_ROSTER_PATTERNS = (
    rf"({'|'.join(_SUBJECT_FAMILY_OF)})\s*(?:名单|列表|清单|名录)",
    rf"哪些\s*({'|'.join(_SUBJECT_FAMILY_OF)})",
    rf"前\s*\d+\s*(?:名|位|个|家|所)?\s*的?\s*({'|'.join(_SUBJECT_FAMILY_OF)})",
)

# 结果侧：金额列与主体标识列的命名特征
_AMOUNT_COLUMN_TOKENS = ("fee", "amt", "pay", "cost", "sum", "amount", "price", "money", "金额", "费用")
# 计数/比率类列是「主体的度量」而非主体标识，如 psn_drug_pairs、patient_count、org_cnt
_METRIC_COLUMN_RE = re.compile(
    r"cnt|count|num|pairs|times|rate|ratio|pct|avg|mean|数量|频次|次数|人数|家数|笔数|条数"
)
_SUBJECT_COLUMN_TOKENS = {
    "person": ("psn", "参保人", "患者"),
    "org": ("fixmedins", "hosp", "org", "机构", "医院", "药店"),
    "doctor": ("pdr", "doctor", "physician", "医生", "医师"),
    "item": ("hilist", "item", "drug", "medc", "药品", "项目", "耗材"),
}


def _required_facets(question: str) -> Set[str]:
    """提取提问明确要求结果集给出的输出要素。"""
    required: Set[str] = set()
    if _AMOUNT_ASK_RE.search(_AMOUNT_THRESHOLD_RE.sub(" ", question)):
        required.add("amount")
    for pattern in _ROSTER_PATTERNS:
        required.update(_SUBJECT_FAMILY_OF[match.group(1)] for match in re.finditer(pattern, question))
    return required


def _facets_of_column(column: str) -> Set[str]:
    """按列名判定单列语义：金额列优先，其次主体标识列，计数/比率列不代表任何要素。"""
    col = (column or "").lower()
    if any(token in col for token in _AMOUNT_COLUMN_TOKENS):
        return {"amount"}
    if _METRIC_COLUMN_RE.search(col):
        return set()
    for facet, tokens in _SUBJECT_COLUMN_TOKENS.items():
        if any(token in col for token in tokens):
            return {facet}
    return set()


def _outermost_select(node: Any) -> Optional[Any]:
    """定位决定输出列的最外层 SELECT；派生表下钻一层，UNION 取首分支。"""
    from sqlglot import exp

    node = node.unnest() if node is not None else None
    if isinstance(node, exp.Subquery):
        node = node.this.unnest()
    if isinstance(node, exp.Union):
        node = node.left.unnest()
    return node if isinstance(node, exp.Select) else None


def _collect_projection_facets(
    proj: Any,
    cte_projections: Mapping[str, Any],
    facets: Set[str],
    seen: Set[str],
    identity_ok: bool = True,
) -> None:
    """聚合函数产出的是度量而非主体标识；金额列在任何位置出现都算金额口径。"""
    from sqlglot import exp

    expr = proj.this if isinstance(proj, exp.Alias) else proj
    identity_ok = identity_ok and next(expr.find_all(exp.AggFunc), None) is None
    for col in expr.find_all(exp.Column):
        name = col.name.lower()
        if not name:
            continue
        column_facets = _facets_of_column(name)
        facets.update(column_facets & {"amount"})
        if identity_ok:
            facets.update(column_facets)
        target = cte_projections.get(name)
        if target is not None and name not in seen:
            seen.add(name)
            _collect_projection_facets(target, cte_projections, facets, seen, identity_ok)


def _is_star_projection(proj: Any) -> bool:
    """`SELECT *` 与 `SELECT t.*` 的输出列无法静态确定；`count(*)` 内部的星号不在此列。"""
    from sqlglot import exp

    return isinstance(proj, exp.Star) or (
        isinstance(proj, exp.Column) and isinstance(proj.this, exp.Star)
    )


def _collect_source_projections(select: Any, into: Dict[str, Any]) -> None:
    """登记 WITH CTE 与 FROM/JOIN 派生表的投影别名，供外层列引用穿透解析。"""
    with_clause = select.args.get("with_")
    sources = [cte.this for cte in with_clause.expressions] if with_clause else []
    from_clause = select.args.get("from_")
    if from_clause is not None:
        sources.append(from_clause.this)
    sources.extend(join.this for join in select.args.get("joins") or [])
    for source in sources:
        source_select = _outermost_select(source)
        for proj in source_select.selects if source_select else []:
            into.setdefault(proj.alias_or_name.lower(), proj)


def _output_column_facets(sql: str) -> Optional[Dict[str, Set[str]]]:
    """解析最外层 SELECT 各输出列的语义 `{列名小写: facets}`；遇到 SELECT * 或解析失败返回 None。"""
    try:
        import sqlglot

        select = _outermost_select(sqlglot.parse_one(sql, read="clickhouse"))
        if select is None or any(_is_star_projection(proj) for proj in select.selects):
            return None
        source_projections: Dict[str, Any] = {}
        _collect_source_projections(select, source_projections)
        facets_by_column: Dict[str, Set[str]] = {}
        for proj in select.selects:
            facets: Set[str] = set()
            _collect_projection_facets(proj, source_projections, facets, set())
            facets_by_column[proj.alias_or_name.lower()] = facets
        return facets_by_column
    except Exception as exc:
        logger.debug(f"[IntentCoverageGuard] SQL projection parse skipped: {type(exc).__name__}")
        return None


def _facets_from_sql(sql: str) -> Optional[Set[str]]:
    """汇总最外层 SELECT 全部输出列的语义；无法确定时返回 None。"""
    facets_by_column = _output_column_facets(sql)
    if facets_by_column is None:
        return None
    facets: Set[str] = set()
    for column_facets in facets_by_column.values():
        facets.update(column_facets)
    return facets


def amount_output_columns(sql: Optional[str]) -> Optional[Set[str]]:
    """
    返回最终 SELECT 中语义为金额的输出列名（小写），穿透 CTE / 派生表别名。

    供确定性金额对账在「列名不含金额语义」时补识别（如 ``sum(det_item_fee_sumamt) AS abnormal_value``）；
    SELECT * 或解析失败返回 None。
    """
    facets_by_column = _output_column_facets(sql or "")
    if facets_by_column is None:
        return None
    return {name for name, facets in facets_by_column.items() if "amount" in facets}


def detect_unanswered_intent(
    question: Optional[str],
    sql: Optional[str],
    rows: Optional[Sequence[Any]],
) -> Tuple[str, ...]:
    """
    返回提问明确要求、却在结果集中完全缺席的输出要素；全部覆盖或无法判定时返回空元组。

    判定来源有两路，任一命中即视为已覆盖：结果集首行列名，以及 SQL 最外层 SELECT 的
    投影表达式 (穿透 CTE 别名，兼容 ``sum(det_item_fee_sumamt) AS abnormal_value`` 这类匿名金额列)。
    """
    required = _required_facets(question or "")
    dict_rows = [row for row in (rows or []) if isinstance(row, dict)]
    if not required or not dict_rows:
        return ()
    present: Set[str] = set()
    for key in dict_rows[0].keys():
        present.update(_facets_of_column(str(key)))
    if sql:
        sql_facets = _facets_from_sql(sql)
        if sql_facets is None:
            return ()
        present.update(sql_facets)
    return tuple(label for facet, label in _FACET_LABELS if facet in required and facet not in present)


def build_deferral_hint(missing: Sequence[str]) -> str:
    """构造回注给 Coder 的定向提示，与其「两阶段基线探测」口径保持一致。"""
    missing_text = "、".join(missing)
    return (
        f"【系统门禁提示｜中间结果未采纳】上一条 SQL 的结果集缺少提问要求的{missing_text}，"
        "属于统计基线或中间结果，不作为最终取证证据。"
        f"请继续执行最终筛查 SQL，并在最终 SELECT 中直接输出{missing_text}以及提问点名的其他列。"
    )


def has_duplicate_sql(sql_history: Optional[Sequence[str]]) -> bool:
    """SQL 历史中是否存在完全重复的语句 (>=2 次)，用于防止复读机循环。"""
    counts = Counter(sql.strip() for sql in (sql_history or []) if sql and sql.strip())
    return bool(counts and max(counts.values()) >= 2)


def get_evidence_deferral(state: Optional[Mapping[str, Any]]) -> Dict[str, Any]:
    """读取当前轮次的推迟采纳状态 `{count, missing, hint}`；无推迟时返回空字典。"""
    return ((state or {}).get("metadata") or {}).get(EVIDENCE_DEFERRAL_KEY) or {}


def is_unresolved_deferral(state: Optional[Mapping[str, Any]], raw_data_list: Sequence[Any]) -> bool:
    """本轮推迟了中间结果却始终未取得可采纳证据——必须按「核查未完成」收尾，严禁落入合规零发现模板。"""
    return bool(get_evidence_deferral(state)) and not raw_data_list


def get_unresolved_intent_facets(state: Optional[Mapping[str, Any]]) -> list[str]:
    """读取推迟预算耗尽后仍未覆盖的提问要素列表；已覆盖时返回空列表。"""
    raw = ((state or {}).get("metadata") or {}).get(INTENT_UNRESOLVED_KEY)
    return list(raw) if isinstance(raw, (list, tuple)) and raw else []


def is_unresolved_intent(state: Optional[Mapping[str, Any]]) -> bool:
    """本轮已耗尽推迟/重试预算且结果仍未回答提问诉求——必须按「核查未完成」收尾。"""
    return bool(get_unresolved_intent_facets(state))


def can_defer_evidence(state: Optional[Mapping[str, Any]]) -> bool:
    """仅当推迟后状态机仍能回到 SQLEXEC 再跑一轮时才推迟，否则按现状采纳。"""
    if not state:
        return False
    if int(get_evidence_deferral(state).get("count") or 0) >= MAX_INTENT_DEFERRALS_PER_TURN:
        return False
    if int(state.get("retry_count") or 0) > 0:
        return False
    return not has_duplicate_sql(state.get("sql_history") or [])


def next_deferral_state(previous: Mapping[str, Any], missing: Sequence[str]) -> Dict[str, Any]:
    """生成本轮推迟后的状态：累加次数并刷新回注提示。"""
    return {
        "count": int((previous or {}).get("count") or 0) + 1,
        "missing": list(missing),
        "hint": build_deferral_hint(missing),
    }


def resolve_deferral_hint(metadata: Optional[Mapping[str, Any]]) -> Optional[str]:
    """提取应回注给 Coder 的推迟提示；无推迟时返回 None。"""
    return get_evidence_deferral({"metadata": metadata}).get("hint")
