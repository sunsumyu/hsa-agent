"""
domains/legal/gates/procedural_advisory.py
==========================================
LangGraph 对抗推演与心证报告自动挂载的程序管辖 + 保证责任神经符号核验辅助器：
在 REPORTER 节点自动汇总 JurisdictionEvaluator 与 GuaranteeEvaluator 的确定性判定结果，
防止大模型遗漏管辖排斥、专属管辖覆盖、一般保证先诉抗辩权或公司担保决议越权风险。
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from domains.legal.gates.guarantee_evaluator import (
    GuaranteeEvaluationResult,
    GuaranteeEvaluator,
)
from domains.legal.gates.jurisdiction_evaluator import (
    JurisdictionEvaluationResult,
    JurisdictionEvaluator,
)

_GUARANTEE_TRIGGER_KWS = ("保证", "担保", "保证人", "担保人", "反担保")
_PROC_MENTION_KWS = ("管辖", "仲裁", "法院", "起诉")
_SUED_PRINCIPAL_KWS = ("已起诉主债务人", "起诉主债务人", "起诉债务人", "已申请仲裁")
_DEMAND_GUARANTOR_KWS = ("催告保证人", "向保证人催告", "通知保证人", "向担保人催款", "仅催告", "只催告")
_CORP_GUARANTOR_KWS = ("公司担保", "公司提供担保", "公司对外担保", "有限公司担保", "公司作为保证人", "公司为")
_RELATED_GUARANTEE_KWS = ("关联担保", "为股东担保", "为实际控制人担保", "为控股股东担保")
_NEG_SH_KWS = ("无股东会决议", "未召开股东会", "未经股东会", "没有股东会决议", "缺少股东会决议", "未提供股东会决议", "未形成股东会决议")
_NEG_BD_KWS = ("无董事会决议", "未经董事会", "没有董事会决议", "未提供董事会决议")


def _parse_guarantee_flags(user_question: str) -> Dict[str, bool]:
    txt = user_question or ""
    has_sh_pos = any(k in txt for k in ("股东会决议", "股东大会决议"))
    has_bd_pos = "董事会决议" in txt
    return {
        "sued_principal_within_period": any(k in txt for k in _SUED_PRINCIPAL_KWS),
        "demanded_guarantor_within_period": any(k in txt for k in _DEMAND_GUARANTOR_KWS),
        "is_corporate_guarantor": any(k in txt for k in _CORP_GUARANTOR_KWS),
        "is_related_party_guarantee": any(k in txt for k in _RELATED_GUARANTEE_KWS),
        "has_shareholder_resolution": has_sh_pos and not any(k in txt for k in _NEG_SH_KWS),
        "has_board_resolution": has_bd_pos and not any(k in txt for k in _NEG_BD_KWS),
        "is_wholly_owned_subsidiary": "全资子公司" in txt,
    }


def _format_jurisdiction_block(jur: JurisdictionEvaluationResult) -> List[str]:
    lines = [
        "【程序管辖与主管核验】",
        f"- {jur.summary}",
        f"- 推荐受案机构：{jur.recommended_venue}（审级：{jur.court_level}）",
    ]
    if jur.risk_flags:
        lines.append(f"- 程序风险标识：{', '.join(jur.risk_flags)}")
    if jur.statute_basis:
        lines.append(f"- 程序依据：{'；'.join(jur.statute_basis)}")
    return lines


def _format_guarantee_block(gua: GuaranteeEvaluationResult) -> List[str]:
    lines = [
        "【保证责任与担保决议核验】",
        f"- {gua.summary}",
        f"- 保证方式：{gua.guarantee_mode} | 保证期间：{gua.statutory_period_months}个月 | 届满免责：{'是' if gua.guarantee_expired else '否'}",
    ]
    if gua.corporate_guarantee_valid is not None:
        lines.append(f"- 公司对外担保决议效力：{'符合法定决议要件' if gua.corporate_guarantee_valid else '存在越权/缺失决议无效风险'}")
    if gua.risk_flags:
        lines.append(f"- 担保风险标识：{', '.join(gua.risk_flags)}")
    if gua.statute_basis:
        lines.append(f"- 担保依据：{'；'.join(gua.statute_basis)}")
    return lines


def build_procedural_and_guarantee_advisory(
    cause_of_action: str,
    user_question: str,
    metrics: Optional[Dict[str, Any]] = None,
) -> Tuple[str, Dict[str, Any]]:
    """对单轮案情自动执行管辖仲裁门禁与保证责任门禁校验，返回 (Markdown片段, 结构化字典)。"""
    q = (user_question or "").strip()
    m = dict(metrics or {})
    principal = m.get("principal_cny")

    jur = JurisdictionEvaluator().evaluate(
        cause_of_action=cause_of_action,
        clause_text=q,
        claim_amount=float(principal) if principal is not None else None,
        cross_province=any(k in q for k in ("跨省", "异地")),
    )

    gua: Optional[GuaranteeEvaluationResult] = None
    if any(k in q for k in _GUARANTEE_TRIGGER_KWS):
        flags = _parse_guarantee_flags(q)
        gua = GuaranteeEvaluator().evaluate(
            guarantee_clause=q,
            principal_due_date=m.get("due_date"),
            claim_date=m.get("filing_date"),
            **flags,
        )

    sections: List[str] = []
    if jur.risk_flags or jur.exclusive_jurisdiction or jur.arbitration_valid or any(k in q for k in _PROC_MENTION_KWS):
        sections.append("\n".join(_format_jurisdiction_block(jur)))
    if gua is not None:
        sections.append("\n".join(_format_guarantee_block(gua)))

    payload = {
        "jurisdiction": jur.model_dump(),
        "guarantee": gua.model_dump() if gua is not None else None,
    }
    return "\n\n".join(sections), payload
