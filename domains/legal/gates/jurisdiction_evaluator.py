"""
domains/legal/gates/jurisdiction_evaluator.py
=============================================
民商事管辖权与仲裁协议效力确定性校验门禁 (Jurisdiction & Arbitration Gate)：
1. 识别“或裁或诉”无效仲裁协议（《仲裁法司法解释》第7条）及约定不明仲裁机构（《仲裁法》第18条）；
2. 识别有效约定仲裁对人民法院主管权的排斥（《仲裁法》第5条、《民诉法》第127条第2项）；
3. 识别建设工程与房屋租赁合同不动产专属管辖对协议管辖的强制覆盖（《民诉法》第34条、《民诉法解释》第28条）；
4. 识别劳动争议仲裁前置程序与最高法〔2021〕法发27号中级/高级法院级别管辖标的门槛。
"""

from __future__ import annotations

import re
from typing import List, Literal, Optional, Tuple

from pydantic import BaseModel, Field

_EXCLUSIVE_REAL_ESTATE_CAUSES = {"建设工程施工合同纠纷", "房屋租赁合同纠纷"}
_ARB_INST_RE = re.compile(
    r"([\u4e00-\u9fa5]{2,20}?(?:国际经济贸易仲裁委员会|国际仲裁院|仲裁委员会|仲裁院|仲裁委))"
)
_LEADING_STOP_PREFIX_RE = re.compile(
    r"^(?:双方|各方|约定|如|发生|产生|争议|纠纷|协商不成|可|应当|须|均应|应|向|由|在|至|经|提交|交由|交|申请|并|或者|或|分别|任选)+"
)
_GENERIC_PREFIXES = {"当地", "有关", "所在地", "任何", "相关", "任意", "某", "上述", "本", "该", ""}
_CHOICE_COURT_KWS: Tuple[str, ...] = (
    "原告住所地",
    "被告住所地",
    "合同履行地",
    "合同签订地",
    "标的物所在地",
    "协议管辖",
)


class JurisdictionEvaluationResult(BaseModel):
    """管辖与仲裁条款神经符号确定性校验结果。"""

    forum: Literal["arbitration", "court"]
    court_level: Literal["基层人民法院", "中级人民法院", "高级人民法院", "不适用（仲裁管辖）"]
    exclusive_jurisdiction: bool = False
    arbitration_valid: bool = False
    arbitration_institution: Optional[str] = None
    recommended_venue: str
    risk_flags: List[str] = Field(default_factory=list)
    statute_basis: List[str] = Field(default_factory=list)
    summary: str


def _extract_concrete_arbitration_institutions(clause_text: str) -> List[str]:
    seen: List[str] = []
    for raw in _ARB_INST_RE.findall(clause_text or ""):
        cleaned = _LEADING_STOP_PREFIX_RE.sub("", raw).strip()
        base = re.sub(r"(?:国际经济贸易仲裁委员会|国际仲裁院|仲裁委员会|仲裁院|仲裁委)$", "", cleaned)
        if not cleaned or base in _GENERIC_PREFIXES or len(base) < 2:
            continue
        if cleaned not in seen:
            seen.append(cleaned)
    return seen


def _evaluate_arbitration_clause(clause_text: str) -> Tuple[Optional[str], List[str], List[str]]:
    """分析非劳动争议仲裁条款：返回 (有效机构或None, risk_flags, statutes)。"""
    has_lit = any(k in clause_text for k in ("起诉", "法院", "诉讼"))
    has_alt = any(k in clause_text for k in ("或", "或者", "也可以", "也可", "亦可", "均可", "任选", "并可"))
    if has_lit and has_alt:
        return (
            None,
            ["INVALID_EITHER_ARBITRATION_OR_LITIGATION"],
            ["《最高人民法院关于适用〈中华人民共和国仲裁法〉若干问题的解释》第七条"],
        )

    institutions = _extract_concrete_arbitration_institutions(clause_text)
    if len(institutions) >= 2:
        return (
            None,
            ["AMBIGUOUS_ARBITRATION_INSTITUTION"],
            ["《中华人民共和国仲裁法》第十八条"],
        )
    if len(institutions) == 1:
        return (
            institutions[0],
            ["ARBITRATION_EXCLUDES_COURT"],
            ["《中华人民共和国仲裁法》第五条", "《中华人民共和国民事诉讼法》第一百二十七条第二项"],
        )
    return (
        None,
        ["AMBIGUOUS_ARBITRATION_INSTITUTION"],
        ["《中华人民共和国仲裁法》第十六条、第十八条"],
    )


def _resolve_court_level(
    claim_amount: Optional[float],
    cross_province: bool,
    risk_flags: List[str],
) -> Literal["基层人民法院", "中级人民法院", "高级人民法院"]:
    if claim_amount is not None and claim_amount >= 5_000_000_000:
        risk_flags.append("HIGH_COURT_THRESHOLD_TRIGGERED")
        return "高级人民法院"
    if claim_amount is not None and (
        claim_amount >= 500_000_000 or (cross_province and claim_amount >= 100_000_000)
    ):
        risk_flags.append("INTERMEDIATE_COURT_THRESHOLD_TRIGGERED")
        return "中级人民法院"
    return "基层人民法院"


def _resolve_court_venue(
    cause_of_action: str,
    clause_text: str,
    risk_flags: List[str],
    statutes: List[str],
) -> Tuple[bool, str]:
    exclusive = cause_of_action in _EXCLUSIVE_REAL_ESTATE_CAUSES
    if exclusive:
        statutes.extend(
            [
                "《中华人民共和国民事诉讼法》第三十四条",
                "《最高人民法院关于适用〈中华人民共和国民事诉讼法〉的解释》第二十八条",
            ]
        )
        if any(k in clause_text for k in _CHOICE_COURT_KWS) and "不动产所在地" not in clause_text:
            risk_flags.append("CHOICE_OF_COURT_OVERRIDDEN_BY_EXCLUSIVE")
            statutes.append("《中华人民共和国民事诉讼法》第三十五条")
        return True, "不动产所在地人民法院（专属管辖）"

    if cause_of_action == "劳动争议纠纷":
        return False, "劳动合同履行地或用人单位所在地劳动人事争议仲裁委员会（仲裁前置）"

    matched_choice = [k for k in ("原告住所地", "被告住所地", "合同履行地", "合同签订地", "标的物所在地") if k in clause_text]
    if matched_choice and "法院" in clause_text:
        statutes.append("《中华人民共和国民事诉讼法》第三十五条")
        return False, f"书面协议管辖：{matched_choice[0]}人民法院"

    if cause_of_action == "民间借贷纠纷":
        statutes.extend(["《中华人民共和国民事诉讼法》第二十四条", "《民诉法解释》第十八条"])
        return False, "被告住所地或合同履行地（接收货币一方所在地）人民法院"

    statutes.append("《中华人民共和国民事诉讼法》第二十四条、第二十九条")
    return False, "被告住所地或合同履行地/侵权行为地人民法院"


class JurisdictionEvaluator:
    """民商事主管与管辖权神经符号判定器。"""

    def evaluate(
        self,
        *,
        cause_of_action: str,
        clause_text: str = "",
        claim_amount: Optional[float] = None,
        cross_province: bool = False,
    ) -> JurisdictionEvaluationResult:
        clause = (clause_text or "").strip()
        risk_flags: List[str] = []
        statutes: List[str] = []

        if cause_of_action == "劳动争议纠纷":
            risk_flags.append("MANDATORY_LABOR_ARBITRATION_PREREQUISITE")
            statutes.append("《中华人民共和国劳动争议调解仲裁法》第五条、第五十条")
        elif "仲裁" in clause:
            valid_inst, arb_flags, arb_statutes = _evaluate_arbitration_clause(clause)
            risk_flags.extend(arb_flags)
            statutes.extend(arb_statutes)
            if valid_inst:
                return JurisdictionEvaluationResult(
                    forum="arbitration",
                    court_level="不适用（仲裁管辖）",
                    arbitration_valid=True,
                    arbitration_institution=valid_inst,
                    recommended_venue=f"{valid_inst}（排斥人民法院主管）",
                    risk_flags=risk_flags,
                    statute_basis=statutes,
                    summary=f"仲裁条款选定机构明确（{valid_inst}），依法排斥人民法院主管。",
                )

        if cause_of_action == "知识产权与商业秘密侵权纠纷":
            risk_flags.append("IP_SPECIALIZED_COURT_NOTICE")
            statutes.append("《最高人民法院关于第一审知识产权民事、行政案件管辖的若干规定》")

        exclusive, venue = _resolve_court_venue(cause_of_action, clause, risk_flags, statutes)
        court_level = _resolve_court_level(claim_amount, cross_province, risk_flags)
        dedup_statutes = list(dict.fromkeys(statutes))
        summary = f"主管归属：人民法院（级别：{court_level}）；管辖地域：{venue}。"
        if risk_flags:
            summary += f" 风险标识：{', '.join(risk_flags)}。"

        return JurisdictionEvaluationResult(
            forum="court",
            court_level=court_level,
            exclusive_jurisdiction=exclusive,
            arbitration_valid=False,
            arbitration_institution=None,
            recommended_venue=venue,
            risk_flags=risk_flags,
            statute_basis=dedup_statutes,
            summary=summary,
        )
