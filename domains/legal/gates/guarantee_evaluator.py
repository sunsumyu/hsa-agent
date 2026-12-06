"""
domains/legal/gates/guarantee_evaluator.py
==========================================
《民法典》保证责任、保证期间与公司对外担保决议神经符号门禁 (Guarantee & Corporate Resolution Gate)：
1. 保证方式推定（《民法典》第686条第2款）：未约定或约定不明一律推定为“一般保证”（享有先诉抗辩权，彻底扭转已废止《担保法》第19条旧规）；
2. 保证期间核算（《民法典》第692条、第693条及《担保制度解释》第32条）：除斥不变期间，未约定或约定“直至主债务本息还清时为止”等不明表述一律按6个月计算；一般保证须在期间内对主债务人“起诉或申请仲裁”，仅向保证人催告不能保存保证债权；
3. 公司对外担保决议审查（《公司法》第15条及《担保制度解释》第7-9条）：关联担保须股东会决议，非关联担保须董事会或股东会决议，全资子公司担保可依法免除决议要求。
"""

from __future__ import annotations

import calendar
import re
from datetime import date, datetime
from typing import List, Literal, Optional, Tuple

from pydantic import BaseModel, Field

_DATE_RE = re.compile(r"(\d{4})[年\-\./](\d{1,2})(?:[月\-\./](\d{1,2}))?")
_EXPLICIT_PERIOD_RE = re.compile(r"保证期间[^\d\n]{0,8}(\d{1,2})\s*(年|个月|月)")
_UNCLEAR_PERIOD_HINTS = ("直至主债务本息还清", "本息还清为止", "还清为止", "清偿完毕为止", "主债务消灭", "承担保证责任直至")


class GuaranteeEvaluationResult(BaseModel):
    """保证方式、保证期间与公司决议效力确定性判定结果。"""

    guarantee_mode: Literal["一般保证", "连带责任保证"]
    statutory_period_months: int
    period_deadline: Optional[str] = None
    guarantee_expired: bool = False
    corporate_guarantee_valid: Optional[bool] = None
    risk_flags: List[str] = Field(default_factory=list)
    statute_basis: List[str] = Field(default_factory=list)
    summary: str


def _parse_exact_date(raw: Optional[str]) -> Optional[date]:
    if not raw:
        return None
    m = _DATE_RE.search(str(raw).strip())
    if not m:
        return None
    year = int(m.group(1))
    month = min(max(int(m.group(2)), 1), 12)
    max_day = calendar.monthrange(year, month)[1]
    day = min(max(int(m.group(3) or max_day), 1), max_day)
    return date(year, month, day)


def _add_months(dt: date, months: int) -> date:
    total = (dt.year * 12 + (dt.month - 1)) + months
    year, month = divmod(total, 12)
    month += 1
    day = min(dt.day, calendar.monthrange(year, month)[1])
    return date(year, month, day)


def _resolve_guarantee_period(clause: str, risk_flags: List[str], statutes: List[str]) -> int:
    statutes.append("《中华人民共和国民法典》第六百九十二条")
    if any(h in clause for h in _UNCLEAR_PERIOD_HINTS):
        risk_flags.append("UNCLEAR_GUARANTEE_PERIOD_DEFAULT_6M")
        statutes.append("《最高人民法院关于适用〈中华人民共和国民法典〉有关担保制度的解释》第三十二条")
        return 6

    m = _EXPLICIT_PERIOD_RE.search(clause)
    if m:
        val = int(m.group(1))
        unit = m.group(2)
        return max(1, val * 12 if unit == "年" else val)
    return 6


def _evaluate_corporate_resolution(
    *,
    is_corporate: bool,
    is_related: bool,
    has_shareholder: bool,
    has_board: bool,
    is_wholly_owned: bool,
    risk_flags: List[str],
    statutes: List[str],
) -> Optional[bool]:
    if not (is_corporate or is_related or is_wholly_owned):
        return None
    statutes.extend(
        [
            "《中华人民共和国公司法》第十五条",
            "《最高人民法院关于适用〈中华人民共和国民法典〉有关担保制度的解释》第七条、第八条",
        ]
    )
    if is_wholly_owned:
        risk_flags.append("EXEMPT_WHOLLY_OWNED_SUBSIDIARY_GUARANTEE")
        return True
    if is_related:
        if has_shareholder:
            return True
        risk_flags.append("MISSING_SHAREHOLDER_RESOLUTION_RELATED_GUARANTEE")
        return False
    if has_shareholder or has_board:
        return True
    risk_flags.append("MISSING_CORPORATE_RESOLUTION_ULTRA_VIRES")
    return False


class GuaranteeEvaluator:
    """《民法典》保证责任与公司担保越权门禁核验器。"""

    def evaluate(
        self,
        *,
        guarantee_clause: str = "",
        principal_due_date: Optional[str] = None,
        claim_date: Optional[str] = None,
        sued_principal_within_period: bool = False,
        demanded_guarantor_within_period: bool = False,
        is_corporate_guarantor: bool = False,
        is_related_party_guarantee: bool = False,
        has_shareholder_resolution: bool = False,
        has_board_resolution: bool = False,
        is_wholly_owned_subsidiary: bool = False,
    ) -> GuaranteeEvaluationResult:
        clause = (guarantee_clause or "").strip()
        risk_flags: List[str] = []
        statutes: List[str] = []

        if "连带" in clause:
            mode: Literal["一般保证", "连带责任保证"] = "连带责任保证"
        else:
            mode = "一般保证"
            if "一般保证" not in clause:
                risk_flags.append("DEFAULT_GENERAL_GUARANTEE_PRESUMPTION")
            statutes.append("《中华人民共和国民法典》第六百八十六条第二款")

        months = _resolve_guarantee_period(clause, risk_flags, statutes)
        due_dt = _parse_exact_date(principal_due_date)
        deadline_str: Optional[str] = None
        expired = False

        if due_dt is not None:
            deadline_dt = _add_months(due_dt, months)
            deadline_str = deadline_dt.isoformat()
            eff_claim = _parse_exact_date(claim_date) or datetime.now().date()
            if mode == "一般保证":
                if eff_claim > deadline_dt and not sued_principal_within_period:
                    expired = True
                    risk_flags.append("GUARANTEE_PERIOD_EXPIRED")
                    statutes.append("《中华人民共和国民法典》第六百九十三条第一款")
                if demanded_guarantor_within_period and not sued_principal_within_period:
                    risk_flags.append("GENERAL_GUARANTEE_REQUIRES_LAWSUIT_NOT_DEMAND")
            else:
                if eff_claim > deadline_dt and not (demanded_guarantor_within_period or sued_principal_within_period):
                    expired = True
                    risk_flags.append("GUARANTEE_PERIOD_EXPIRED")
                    statutes.append("《中华人民共和国民法典》第六百九十三条第二款")

        corp_valid = _evaluate_corporate_resolution(
            is_corporate=is_corporate_guarantor,
            is_related=is_related_party_guarantee,
            has_shareholder=has_shareholder_resolution,
            has_board=has_board_resolution,
            is_wholly_owned=is_wholly_owned_subsidiary,
            risk_flags=risk_flags,
            statutes=statutes,
        )
        dedup_statutes = list(dict.fromkeys(statutes))
        summary = f"保证方式：{mode}；保证期间：{months}个月" + (f"（届满日 {deadline_str}）" if deadline_str else "")
        if expired:
            summary += "；保证期间已届满免责。"
        elif corp_valid is False:
            summary += "；公司对外担保欠缺法定决议要件，存在越权无效风险。"
        else:
            summary += "。"

        return GuaranteeEvaluationResult(
            guarantee_mode=mode,
            statutory_period_months=months,
            period_deadline=deadline_str,
            guarantee_expired=expired,
            corporate_guarantee_valid=corp_valid,
            risk_flags=risk_flags,
            statute_basis=dedup_statutes,
            summary=summary,
        )
