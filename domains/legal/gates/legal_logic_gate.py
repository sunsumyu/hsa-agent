from datetime import datetime
import re
from typing import Any, Dict, List, Optional
from loguru import logger
from cores.gates.base_gate import BaseSymbolicGate, GateResult
from domains.legal.gates.limitation_calculator import LimitationCalculator
from domains.legal.gates.usury_evaluator import UsuryEvaluator
from domains.legal.gates.estoppel_detector import EstoppelDetector
from domains.legal.registry.statute_registry import statute_registry

_PEREMPTORY_CAUSES = {"建设工程施工合同纠纷", "房屋租赁合同纠纷"}
_VOLUNTARY_CLAMP_HINTS = ("按4倍LPR", "按四倍LPR", "调减至4倍", "调减至四倍", "按法定上限", "4倍LPR以内", "四倍LPR以内")
_LEGACY_LIMITATION_KWS = ("逾期3年", "超过3年", "逾期四年", "逾期三年", "逾期4年", "一直未催告", "时效届满", "超过诉讼时效")
_DEMAND_EVIDENCE_KWS = ("微信", "催告", "催款", "对账", "律师函", "中断", "履行请求")


class LegalLogicGate(BaseSymbolicGate):
    def __init__(self):
        self.limitation_calc = LimitationCalculator()
        self.usury_eval = UsuryEvaluator()
        self.estoppel_detector = EstoppelDetector()

    def _check_limitation(
        self,
        *,
        cause: str,
        all_narratives: str,
        evidence_titles: List[str],
        metrics: Dict[str, Any],
    ) -> Optional[GateResult]:
        has_demand_evidence = any(
            any(k in title for k in _DEMAND_EVIDENCE_KWS) for title in evidence_titles
        )
        due_date = metrics.get("due_date")
        filing_date = metrics.get("filing_date") or datetime.now().strftime("%Y-%m-%d")
        demand_dates = list(metrics.get("demand_dates") or [])
        is_peremptory = cause in _PEREMPTORY_CAUSES

        if due_date:
            # 兼容仅提交了未解析日期的微信/催告公证凭证之普通诉讼时效案件
            if (not is_peremptory) and (not demand_dates) and has_demand_evidence:
                return None
            try:
                lim_res = self.limitation_calc.evaluate(
                    due_date=str(due_date),
                    demand_dates=demand_dates,
                    filing_date=str(filing_date),
                    cause_of_action=cause,
                )
                if lim_res.is_expired:
                    return GateResult(
                        passed=False,
                        reason=f"诉讼时效届满风险预警：{lim_res.warning}",
                        error_code="ERR_LIMITATION_EXPIRED",
                    )
                return None
            except ValueError as exc:
                logger.debug(f"[LegalLogicGate] 日期解析跳过，回退关键词时效检查: {exc}")

        has_limitation_issue = any(k in all_narratives for k in _LEGACY_LIMITATION_KWS)
        if has_limitation_issue and not has_demand_evidence:
            return GateResult(
                passed=False,
                reason="诉讼时效届满风险预警：涉案债务已超过法定三年诉讼时效期间，且在案材料未见时效内催告或债务自认等中断凭证，面临严重败诉风险，建议补充时效中断证据。",
                error_code="ERR_LIMITATION_EXPIRED",
            )
        return None

    def _check_usury(
        self,
        *,
        all_narratives: str,
        metrics: Dict[str, Any],
    ) -> Optional[GateResult]:
        if any(hint in all_narratives for hint in _VOLUNTARY_CLAMP_HINTS):
            return None

        annual_rate_pct = metrics.get("annual_interest_rate_pct")
        if annual_rate_pct is None:
            match = re.search(r"年(?:利(?:率)?)?[:：\s]*(\d+(?:\.\d+)?)%", all_narratives)
            if match:
                annual_rate_pct = float(match.group(1))
        if annual_rate_pct is None:
            return None

        disguised_pct = float(metrics.get("disguised_fee_rate_pct") or 0.0)
        principal = float(metrics.get("principal_cny") or 100000.0)
        contract_date = metrics.get("contract_date")
        usury_res = self.usury_eval.evaluate(
            float(annual_rate_pct) / 100.0,
            lpr_benchmark=None,
            principal=principal,
            contract_date=contract_date,
            disguised_fees_rate=disguised_pct / 100.0,
        )
        if usury_res.is_usurious:
            return GateResult(
                passed=False,
                reason=f"高额利息红线门禁拦截：{usury_res.clamping_notice} 建议调减利息诉求至法定4倍LPR以内。",
                error_code="ERR_USURY_EXCEEDS_CEILING",
            )
        return None

    def evaluate(self, state: Dict[str, Any]) -> GateResult:
        cause = state.get("metadata", {}).get("cause", "民间借贷纠纷")
        schema = statute_registry.get_cause_of_action(cause)

        evidence_items = state.get("evidence_items", [])
        evidence_titles = [
            e.title if hasattr(e, "title") else e.get("title", "")
            for e in evidence_items
        ]

        # 1. 实践合同款项交付硬门禁
        if schema and schema.get_element("actual_delivery"):
            has_delivery = any(
                any(k in title for k in ["转账", "流水", "回单", "收据", "支付", "汇款"])
                for title in evidence_titles
            )
            if not has_delivery:
                return GateResult(
                    passed=False,
                    reason="款项交付凭证缺失：自然人之间借贷属于实践合同，仅凭借条未提供转账流水或收条，交付要件未达成。",
                    error_code="ERR_DELIVERY_EVIDENCE_MISSING",
                )

        # 2. 诉求自相矛盾门禁
        claims = [
            f.narrative if hasattr(f, "narrative") else f.get("narrative", "")
            for f in state.get("case_facts", [])
        ]
        estoppel_res = self.estoppel_detector.evaluate(claims)
        if estoppel_res.has_contradiction:
            return GateResult(
                passed=False,
                reason=estoppel_res.explanation,
                error_code="ERR_ESTOPPEL_CONTRADICTION",
            )

        meta = state.get("metadata") or {}
        all_narratives = " ".join(claims) + " " + meta.get("user_question", "")
        metrics = state.get("structured_metrics")
        if not metrics:
            from domains.legal.agents.fact_extractor import extract_case_metrics

            metrics = extract_case_metrics(all_narratives)

        # 3. 诉讼时效与法定除斥期间确定性测算门禁
        lim_gate = self._check_limitation(
            cause=cause,
            all_narratives=all_narratives,
            evidence_titles=evidence_titles,
            metrics=metrics,
        )
        if lim_gate is not None:
            return lim_gate

        # 4. 历史 LPR 基准与穿透式利息上限门禁
        usury_gate = self._check_usury(all_narratives=all_narratives, metrics=metrics)
        if usury_gate is not None:
            return usury_gate

        return GateResult(passed=True)
