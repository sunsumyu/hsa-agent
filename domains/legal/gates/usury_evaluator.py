from typing import Optional
from pydantic import BaseModel

from domains.legal.gates.lpr_table import get_lpr_for_date


class UsuryEvaluationResult(BaseModel):
    is_usurious: bool
    contract_rate: float
    ceiling_rate: float
    enforceable_rate: float
    excess_rate: float
    clamping_notice: Optional[str] = None
    effective_rate: float = 0.0
    lpr_benchmark: float = 0.0
    lpr_effective_date: Optional[str] = None
    enforceable_annual_interest: float = 0.0
    excess_annual_interest: float = 0.0


class UsuryEvaluator:
    CEILING_MULTIPLIER = 4.0

    def evaluate(
        self,
        contract_rate: float,
        lpr_benchmark: Optional[float] = None,
        principal: float = 100000.0,
        *,
        contract_date: Optional[str] = None,
        disguised_fees_rate: float = 0.0,
    ) -> UsuryEvaluationResult:
        """评估约定利率及变相费用穿透后的综合资金成本是否突破 4 倍 LPR 红线。"""
        lpr_eff_date: Optional[str] = None
        if lpr_benchmark is None:
            resolved_lpr, lpr_eff_date = get_lpr_for_date(contract_date)
        else:
            resolved_lpr = float(lpr_benchmark)

        fee_rate = max(0.0, float(disguised_fees_rate or 0.0))
        effective_rate = round(float(contract_rate) + fee_rate, 4)
        ceiling_rate = round(resolved_lpr * self.CEILING_MULTIPLIER, 4)
        is_usurious = effective_rate > ceiling_rate

        if is_usurious:
            enforceable_rate = ceiling_rate
            excess_rate = round(effective_rate - ceiling_rate, 4)
            lpr_src = f"合同成立时({lpr_eff_date})" if lpr_eff_date else "起诉时"
            if fee_rate > 0:
                notice = (
                    f"穿透综合年化资金成本 {effective_rate * 100:.1f}% "
                    f"(约定利率 {contract_rate * 100:.1f}% + 变相服务/咨询费 {fee_rate * 100:.1f}%) "
                    f"超过司法解释上限 {ceiling_rate * 100:.1f}% "
                    f"({lpr_src}一年期LPR {resolved_lpr * 100:.2f}% 的4倍)。"
                    f"超出部分年利率 {excess_rate * 100:.2f}% 法院不予支持。"
                )
            else:
                notice = (
                    f"约定年利率 {contract_rate * 100:.1f}% 超过司法解释上限 {ceiling_rate * 100:.1f}% "
                    f"({lpr_src}一年期LPR {resolved_lpr * 100:.2f}% 的4倍)。"
                    f"超出部分年利率 {excess_rate * 100:.2f}% 法院不予支持。"
                )
        else:
            enforceable_rate = effective_rate
            excess_rate = 0.0
            notice = None

        enforceable_interest = round(float(principal) * enforceable_rate, 2)
        excess_interest = round(float(principal) * excess_rate, 2)

        return UsuryEvaluationResult(
            is_usurious=is_usurious,
            contract_rate=contract_rate,
            ceiling_rate=ceiling_rate,
            enforceable_rate=enforceable_rate,
            excess_rate=excess_rate,
            clamping_notice=notice,
            effective_rate=effective_rate,
            lpr_benchmark=resolved_lpr,
            lpr_effective_date=lpr_eff_date,
            enforceable_annual_interest=enforceable_interest,
            excess_annual_interest=excess_interest,
        )
