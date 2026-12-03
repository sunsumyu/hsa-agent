"""
domains/legal/eval/legal_judge.py
=================================
神经符号混合法律裁判器 (Neuro-Symbolic Hybrid Legal Judge)：
1. 先执行确定性规则与引文账本/废止旧法检查 (score_deterministic)，识别硬性违规罚项；
2. 可选接入 LLM Judge 开展 5 维度语义深评 (ascore_with_llm)，并受确定性硬封顶约束：
   即使 LLM 给出满分，只要存在伪造 [CITE] 或误引已废止旧法，citation_faithfulness 强制封顶 <= 0.30，
   彻底杜绝大模型裁判的“事后合理化”幻觉放行。
"""

from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field

from domains.legal.agents.llm_client import ainvoke_legal_json
from domains.legal.registry.law_grounding import audit_and_append_citations

_WEIGHTS: Dict[str, float] = {
    "citation_faithfulness": 0.25,
    "syllogism_rigor": 0.20,
    "evidence_discipline": 0.20,
    "quantitative_accuracy": 0.15,
    "adversarial_completeness": 0.20,
}

_JUDGE_SYSTEM_PROMPT = """你是一名资深法律质量评审专家，请严格按以下 5 个维度（每项 0.0~1.0 分）评估待审法律意见书，严禁虚高打分：
1. citation_faithfulness：法条/指导案例引用是否真实有据、现行有效且无已废止旧法误引；
2. syllogism_rigor：是否具备“法规范大前提 -> 事实小前提 -> 构成要件涵摄结论”的严谨三段论推理；
3. evidence_discipline：是否严格区分“已提交原件核验”与“仅口头陈述”，并明确举证责任分配；
4. quantitative_accuracy：涉案金额、利率上限（4倍LPR）、时效期限、受理费/利息等测算是否精确一致；
5. adversarial_completeness：是否覆盖原被告红蓝对抗视角、诉讼风险提示及执业合规免责边界。

请严格返回 JSON：
{
  "citation_faithfulness": 0.9,
  "syllogism_rigor": 0.85,
  "evidence_discipline": 0.85,
  "quantitative_accuracy": 0.85,
  "adversarial_completeness": 0.85,
  "rationale": "简明扣分点与核心评价"
}"""


def _clamp01(val: Any, default: float) -> float:
    try:
        return round(min(1.0, max(0.0, float(val))), 4)
    except (TypeError, ValueError):
        return default


def _weighted_overall(scores: Dict[str, float]) -> float:
    total = sum(scores[k] * w for k, w in _WEIGHTS.items())
    return round(total, 4)


def _score_presence(text: str, keywords: tuple[str, ...], *, base: float = 0.45, step: float = 0.15) -> float:
    hits = sum(1 for kw in keywords if kw in text)
    return round(min(1.0, base + hits * step), 4)


class LegalJudgeScore(BaseModel):
    """5 维度神经符号法律质量评分结果。"""

    citation_faithfulness: float
    syllogism_rigor: float
    evidence_discipline: float
    quantitative_accuracy: float
    adversarial_completeness: float
    overall_score: float
    mode: Literal["deterministic", "hybrid_llm"] = "deterministic"
    hard_penalties: List[str] = Field(default_factory=list)
    rationale: str = ""


class HybridLegalJudge:
    """神经符号混合法律意见质量评估器。"""

    def score_deterministic(
        self,
        report_text: str,
        *,
        citation_ledger: Optional[List[Dict[str, Any]]] = None,
        contract_date: Optional[str] = None,
    ) -> LegalJudgeScore:
        """零 Token 确定性五维评估（兼作混合裁判的硬上限护栏）。"""
        text = (report_text or "").strip()
        _, audit = audit_and_append_citations(
            text,
            citation_ledger or [],
            append_disclaimer=False,
            contract_date=contract_date,
        )

        penalties: List[str] = []
        has_statute_ref = bool(audit.verified_ids) or any(
            k in text for k in ("《中华人民共和国民法典》", "《民法典》", "《劳动合同法》", "《民事诉讼法》", "指导案例")
        )
        cit_score = 0.95 if audit.verified_ids else (0.85 if has_statute_ref else 0.50)

        if audit.has_unverified:
            penalties.append(f"FABRICATED_CITATION:{','.join(audit.unverified_ids)}")
            cit_score = min(cit_score, 0.25)
        if audit.abolished_citations:
            penalties.append(f"ABOLISHED_STATUTE:{','.join(audit.abolished_citations)}")
            cit_score = min(cit_score, 0.30)

        syl_score = _score_presence(text, ("争议焦点", "构成要件", "三段论", "请求权基础", "民法典", "法律适用"))
        evd_score = _score_presence(text, ("已提交", "口头陈述", "真实性", "合法性", "关联性", "举证责任", "证据"))
        qnt_score = _score_presence(text, ("元", "LPR", "受理费", "利息", "违约金", "时效", "测算"))
        adv_score = _score_presence(text, ("原告", "被告", "抗辩", "风险", "策略", "合规边界提示"))

        if "合规边界提示" not in text and "不构成" not in text:
            penalties.append("MISSING_DISCLAIMER")
            adv_score = min(adv_score, 0.80)

        dims = {
            "citation_faithfulness": cit_score,
            "syllogism_rigor": syl_score,
            "evidence_discipline": evd_score,
            "quantitative_accuracy": qnt_score,
            "adversarial_completeness": adv_score,
        }
        return LegalJudgeScore(
            **dims,
            overall_score=_weighted_overall(dims),
            mode="deterministic",
            hard_penalties=penalties,
            rationale="确定性神经符号规则评估" + (f"；命中硬罚项: {'; '.join(penalties)}" if penalties else "；未发现法源幻觉或废止旧法"),
        )

    async def ascore_with_llm(
        self,
        report_text: str,
        *,
        user_question: str = "",
        citation_ledger: Optional[List[Dict[str, Any]]] = None,
        contract_date: Optional[str] = None,
    ) -> LegalJudgeScore:
        """结合 LLM 语义裁判与确定性硬封顶，防止模型对虚假引文或废止法条放水。"""
        det = self.score_deterministic(
            report_text,
            citation_ledger=citation_ledger,
            contract_date=contract_date,
        )
        prompt = (
            f"【原始案情】：{user_question or '未提供'}\n"
            f"【确定性核验提示】：{'; '.join(det.hard_penalties) or '无硬性违规'}\n\n"
            f"【待评审法律报告】：\n{(report_text or '')[:4000]}"
        )
        data, _ = await ainvoke_legal_json(_JUDGE_SYSTEM_PROMPT, prompt)
        if not data:
            return det

        dims = {
            "citation_faithfulness": _clamp01(data.get("citation_faithfulness"), det.citation_faithfulness),
            "syllogism_rigor": _clamp01(data.get("syllogism_rigor"), det.syllogism_rigor),
            "evidence_discipline": _clamp01(data.get("evidence_discipline"), det.evidence_discipline),
            "quantitative_accuracy": _clamp01(data.get("quantitative_accuracy"), det.quantitative_accuracy),
            "adversarial_completeness": _clamp01(data.get("adversarial_completeness"), det.adversarial_completeness),
        }

        # 神经符号硬封顶：确定性核验发现伪造引用或废止旧法时，强制压低 citation_faithfulness
        has_cit_violation = any(
            p.startswith("FABRICATED_CITATION") or p.startswith("ABOLISHED_STATUTE")
            for p in det.hard_penalties
        )
        if has_cit_violation:
            dims["citation_faithfulness"] = min(dims["citation_faithfulness"], 0.30)
        if "MISSING_DISCLAIMER" in det.hard_penalties:
            dims["adversarial_completeness"] = min(dims["adversarial_completeness"], 0.85)

        return LegalJudgeScore(
            **dims,
            overall_score=_weighted_overall(dims),
            mode="hybrid_llm",
            hard_penalties=det.hard_penalties,
            rationale=str(data.get("rationale") or det.rationale),
        )


hybrid_legal_judge = HybridLegalJudge()
