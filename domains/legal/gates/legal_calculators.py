"""
domains/legal/gates/legal_calculators.py
========================================
法庭级确定性法律定量计算器（严禁由 LLM 心算金额/利息/费用）：
1. 案件受理费与财产保全费测算（《诉讼费用交纳办法》第13条、第14条、第16条）
2. 历史 LPR 分段计息计算器（自动按央行 LPR 历次调息节点分段核算）
3. 强制执行加倍迟延履行利息计算器（《民事诉讼法》第260条，日万分之1.75）
4. 劳动争议 N / N+1 / 2N 赔偿金与未签书面合同二倍工资差额计算器（含三倍社平封顶）
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from loguru import logger
from pydantic import BaseModel, Field

from domains.legal.gates.lpr_table import LPR_1Y_HISTORY, get_lpr_for_date, normalize_date_str

_LITIGATION_BRACKETS: Tuple[Tuple[float, float, float], ...] = (
    (10_000.0, 0.0, 50.0),
    (100_000.0, 0.025, -200.0),
    (200_000.0, 0.020, 300.0),
    (500_000.0, 0.015, 1300.0),
    (1_000_000.0, 0.010, 3800.0),
    (2_000_000.0, 0.009, 4800.0),
    (5_000_000.0, 0.008, 6800.0),
    (10_000_000.0, 0.007, 11800.0),
    (20_000_000.0, 0.006, 21800.0),
)


class LitigationFeeResult(BaseModel):
    subject_amount: float
    full_fee: float
    payable_fee: float
    summary_procedure: bool = False
    preservation_fee: float = 0.0
    statute_basis: str = "《诉讼费用交纳办法》第十三条、第十四条、第十六条"


class InterestSegment(BaseModel):
    start_date: str
    end_date: str
    days: int
    lpr_rate: float
    applied_annual_rate: float
    interest: float


class SegmentedInterestResult(BaseModel):
    principal: float
    start_date: str
    end_date: str
    multiplier: float
    total_days: int
    total_interest: float
    segments: List[InterestSegment] = Field(default_factory=list)
    statute_basis: str = "《最高人民法院关于审理民间借贷案件适用法律若干问题的规定》第二十八条"


class DelayInterestResult(BaseModel):
    principal: float
    start_date: str
    end_date: str
    days: int
    daily_rate: float = 0.000175
    delay_interest: float
    statute_basis: str = "《中华人民共和国民事诉讼法》第二百六十条"


class LaborCompensationResult(BaseModel):
    monthly_salary: float
    tenure_months: int
    years_n: float
    capped_salary: float
    capped_n: float
    is_high_earner_capped: bool = False
    severance_n: float
    notice_pay_n_plus_1: float
    illegal_termination_2n: float
    unsigned_double_wage_diff: float
    statute_basis: str = "《中华人民共和国劳动合同法》第四十七条、第八十二条、第八十七条"


def calculate_litigation_fee(amount: float, *, summary_procedure: bool = False) -> LitigationFeeResult:
    """依《诉讼费用交纳办法》分档累进计算财产案件受理费及财产保全申请费。"""
    amt = max(0.0, float(amount))
    full_fee = amt * 0.005 + 41800.0
    for upper, rate, offset in _LITIGATION_BRACKETS:
        if amt <= upper:
            full_fee = amt * rate + offset
            break
    full_fee = round(max(50.0, full_fee), 2)
    payable_fee = round(full_fee * 0.5, 2) if summary_procedure else full_fee

    if amt <= 1000.0:
        pres_fee = 30.0
    elif amt <= 100_000.0:
        pres_fee = round(30.0 + (amt - 1000.0) * 0.01, 2)
    else:
        pres_fee = round(min(5000.0, 1020.0 + (amt - 100_000.0) * 0.005), 2)

    return LitigationFeeResult(
        subject_amount=round(amt, 2),
        full_fee=full_fee,
        payable_fee=payable_fee,
        summary_procedure=summary_procedure,
        preservation_fee=pres_fee,
    )


def calculate_segmented_lpr_interest(
    principal: float,
    start_date: str,
    end_date: str,
    *,
    multiplier: float = 1.0,
) -> SegmentedInterestResult:
    """按央行一年期 LPR 历次公布日自动分段计算利息。"""
    s_norm = normalize_date_str(start_date)
    e_norm = normalize_date_str(end_date)
    if not s_norm or not e_norm:
        raise ValueError("起止日期格式无法解析，请使用 YYYY-MM-DD 格式")

    dt_start = datetime.strptime(s_norm, "%Y-%m-%d")
    dt_end = datetime.strptime(e_norm, "%Y-%m-%d")
    if dt_end <= dt_start:
        return SegmentedInterestResult(
            principal=round(float(principal), 2),
            start_date=s_norm,
            end_date=e_norm,
            multiplier=multiplier,
            total_days=0,
            total_interest=0.0,
        )

    split_points: List[Tuple[str, float]] = [(s_norm, get_lpr_for_date(s_norm)[0])]
    for eff_date, rate in LPR_1Y_HISTORY:
        if s_norm < eff_date < e_norm:
            split_points.append((eff_date, rate))

    segments: List[InterestSegment] = []
    for idx, (seg_s, lpr_rate) in enumerate(split_points):
        seg_e = split_points[idx + 1][0] if idx + 1 < len(split_points) else e_norm
        days = (datetime.strptime(seg_e, "%Y-%m-%d") - datetime.strptime(seg_s, "%Y-%m-%d")).days
        if days <= 0:
            continue
        applied_rate = round(lpr_rate * float(multiplier), 6)
        seg_interest = round(float(principal) * applied_rate * (days / 365.0), 2)
        segments.append(
            InterestSegment(
                start_date=seg_s,
                end_date=seg_e,
                days=days,
                lpr_rate=lpr_rate,
                applied_annual_rate=applied_rate,
                interest=seg_interest,
            )
        )

    total_days = sum(seg.days for seg in segments)
    total_interest = round(sum(seg.interest for seg in segments), 2)
    return SegmentedInterestResult(
        principal=round(float(principal), 2),
        start_date=s_norm,
        end_date=e_norm,
        multiplier=float(multiplier),
        total_days=total_days,
        total_interest=total_interest,
        segments=segments,
    )


def calculate_delay_execution_interest(principal: float, start_date: str, end_date: str) -> DelayInterestResult:
    """按《民事诉讼法》第260条计算日万分之1.75加倍迟延履行利息。"""
    s_norm = normalize_date_str(start_date)
    e_norm = normalize_date_str(end_date)
    if not s_norm or not e_norm:
        raise ValueError("迟延履行起止日期格式无法解析，请使用 YYYY-MM-DD 格式")
    days = max(0, (datetime.strptime(e_norm, "%Y-%m-%d") - datetime.strptime(s_norm, "%Y-%m-%d")).days)
    interest = round(float(principal) * days * 0.000175, 2)
    return DelayInterestResult(
        principal=round(float(principal), 2),
        start_date=s_norm,
        end_date=e_norm,
        days=days,
        delay_interest=interest,
    )


def calculate_labor_compensation(
    monthly_salary: float,
    tenure_months: int,
    *,
    local_avg_salary: Optional[float] = None,
    unsigned_months: int = 0,
) -> LaborCompensationResult:
    """依《劳动合同法》计算经济补偿金 N、代通知金 N+1、违法解除赔偿金 2N 与二倍工资差额。"""
    sal = max(0.0, float(monthly_salary))
    months = max(0, int(tenure_months))
    full_years, rem = divmod(months, 12)
    raw_n = full_years + (1.0 if rem >= 6 else (0.5 if rem > 0 else 0.0))

    is_capped = False
    capped_salary = round(sal, 2)
    capped_n = raw_n
    if local_avg_salary and local_avg_salary > 0 and sal > 3.0 * float(local_avg_salary):
        is_capped = True
        capped_salary = round(3.0 * float(local_avg_salary), 2)
        capped_n = min(raw_n, 12.0)

    severance_n = round(capped_salary * capped_n, 2)
    notice_pay = round(severance_n + sal, 2)
    illegal_2n = round(2.0 * severance_n, 2)
    double_wage_diff = round(min(max(0, int(unsigned_months) - 1), 11) * sal, 2)

    return LaborCompensationResult(
        monthly_salary=round(sal, 2),
        tenure_months=months,
        years_n=raw_n,
        capped_salary=capped_salary,
        capped_n=capped_n,
        is_high_earner_capped=is_capped,
        severance_n=severance_n,
        notice_pay_n_plus_1=notice_pay,
        illegal_termination_2n=illegal_2n,
        unsigned_double_wage_diff=double_wage_diff,
    )


def build_quantitative_summary(cause: str, metrics: Dict[str, Any]) -> str:
    """基于结构化指标生成确定性法庭定量核算清单，供报告注入与防 LLM 心算。"""
    principal = metrics.get("principal_cny")
    if not principal or float(principal) <= 0:
        return ""

    amt = float(principal)
    fee_res = calculate_litigation_fee(amt)
    lines = [
        "### 🧮 确定性司法定量测算清单（程序核算）",
        f"- **标的金额基数**: 人民币 `{amt:,.2f}` 元",
        f"- **一审案件受理费**: 全额 `{fee_res.full_fee:,.2f}` 元（简易程序减半 `{round(fee_res.full_fee * 0.5, 2):,.2f}` 元）；"
        f"**财产保全申请费**: `{fee_res.preservation_fee:,.2f}` 元 *(依据：{fee_res.statute_basis})*",
    ]

    due_date = metrics.get("due_date")
    filing_date = metrics.get("filing_date") or datetime.now().strftime("%Y-%m-%d")
    if due_date and normalize_date_str(str(due_date)):
        try:
            lpr_1x = calculate_segmented_lpr_interest(amt, str(due_date), str(filing_date), multiplier=1.0)
            lpr_4x = calculate_segmented_lpr_interest(amt, str(due_date), str(filing_date), multiplier=4.0)
            if lpr_1x.total_days > 0:
                lines.append(
                    f"- **分段 LPR 逾期利息测算 ({lpr_1x.start_date} 至 {lpr_1x.end_date}, 共 {lpr_1x.total_days} 天, "
                    f"跨越 {len(lpr_1x.segments)} 个 LPR 调息周期)**:\n"
                    f"  - 按 **1 倍同期 LPR** 逾期资金占用利息：`{lpr_1x.total_interest:,.2f}` 元\n"
                    f"  - 按 **4 倍同期 LPR** 法定利率上限：`{lpr_4x.total_interest:,.2f}` 元"
                )
        except ValueError as exc:
            logger.debug(f"[LegalCalculators] 分段计息日期跳过: {exc}")

    if "劳动" in (cause or ""):
        lines.append("- **劳动补偿口径提示**: 支持 N / N+1 / 2N 及未签书面合同第2至12个月二倍工资差额精算（高薪人员按当地社平工资三倍及12年双封顶）。")

    return "\n".join(lines)
