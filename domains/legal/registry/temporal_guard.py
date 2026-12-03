"""
domains/legal/registry/temporal_guard.py
========================================
法源时空效力与废止法规防误引守卫：
1. 拦截在新法生效后仍误引已废止旧法（如《合同法》《侵权责任法》《物权法》《担保法》《24%/36%两线三区》）；
2. 对 2021-01-01 以前成立的法律事实，自动触发《民法典时间效力规定》溯及力衔接提示。
"""

from __future__ import annotations

import re
from typing import Dict, List, Optional, Tuple

from pydantic import BaseModel, Field

from domains.legal.gates.lpr_table import normalize_date_str

_CIVIL_CODE_EFFECTIVE_DATE = "2021-01-01"
_EXPLICIT_CONTEXT_HINTS = ("已废止", "废止前", "原《", "旧法", "已被民法典替代", "不再适用")

# (旧法简称/全称, 废止日期, 现行替代法源)
ABOLISHED_STATUTES: Tuple[Tuple[str, str, str], ...] = (
    ("《中华人民共和国合同法》", "2021-01-01", "《中华人民共和国民法典》合同编"),
    ("《合同法》", "2021-01-01", "《中华人民共和国民法典》合同编"),
    ("《中华人民共和国侵权责任法》", "2021-01-01", "《中华人民共和国民法典》侵权责任编"),
    ("《侵权责任法》", "2021-01-01", "《中华人民共和国民法典》侵权责任编"),
    ("《中华人民共和国物权法》", "2021-01-01", "《中华人民共和国民法典》物权编"),
    ("《物权法》", "2021-01-01", "《中华人民共和国民法典》物权编"),
    ("《中华人民共和国担保法》", "2021-01-01", "《中华人民共和国民法典》及担保制度司法解释"),
    ("《担保法》", "2021-01-01", "《中华人民共和国民法典》及担保制度司法解释"),
    ("《中华人民共和国婚姻法》", "2021-01-01", "《中华人民共和国民法典》婚姻家庭编"),
    ("《婚姻法》", "2021-01-01", "《中华人民共和国民法典》婚姻家庭编"),
    ("《中华人民共和国民法通则》", "2021-01-01", "《中华人民共和国民法典》总则编"),
    ("《民法通则》", "2021-01-01", "《中华人民共和国民法典》总则编"),
    ("《中华人民共和国民法总则》", "2021-01-01", "《中华人民共和国民法典》总则编"),
    ("《民法总则》", "2021-01-01", "《中华人民共和国民法典》总则编"),
    ("两线三区", "2020-08-20", "2020年修订版民间借贷司法解释（合同成立时一年期LPR四倍上限）"),
    ("24%和36%", "2020-08-20", "2020年修订版民间借贷司法解释（一年期LPR四倍上限）"),
)


class AbolishedCitationHit(BaseModel):
    statute_name: str
    abolished_date: str
    replacement: str


class TemporalAuditResult(BaseModel):
    abolished_hits: List[AbolishedCitationHit] = Field(default_factory=list)
    needs_retroactivity_notice: bool = False
    retroactivity_notice: Optional[str] = None
    contract_date: Optional[str] = None


def check_temporal_statute_validity(
    text: str,
    *,
    contract_date: Optional[str] = None,
) -> TemporalAuditResult:
    """检查法律文本中是否存在对已废止法源的误引及跨民法典时间效力衔接需求。"""
    raw = text or ""
    norm_date = normalize_date_str(contract_date)
    needs_retro = bool(norm_date and norm_date < _CIVIL_CODE_EFFECTIVE_DATE)
    retro_notice = (
        f"涉案合同/法律事实发生于 {norm_date}（《民法典》2021-01-01 施行前），"
        "依据《最高人民法院关于适用〈中华人民共和国民法典〉时间效力的若干规定》，"
        "原则上适用当时的法律、司法解释，但新法更有利于保护民事主体合法权益或属持续性履行情形的除外。"
    ) if needs_retro else None

    hits: List[AbolishedCitationHit] = []
    seen_replacements: set[str] = set()
    for name, abolished_date, replacement in ABOLISHED_STATUTES:
        if replacement in seen_replacements:
            continue
        if norm_date and norm_date < abolished_date:
            continue
        for m in re.finditer(re.escape(name), raw):
            window = raw[max(0, m.start() - 12) : min(len(raw), m.end() + 18)]
            if any(hint in window for hint in _EXPLICIT_CONTEXT_HINTS):
                continue
            hits.append(
                AbolishedCitationHit(
                    statute_name=name,
                    abolished_date=abolished_date,
                    replacement=replacement,
                )
            )
            seen_replacements.add(replacement)
            break

    return TemporalAuditResult(
        abolished_hits=hits,
        needs_retroactivity_notice=needs_retro,
        retroactivity_notice=retro_notice,
        contract_date=norm_date,
    )
