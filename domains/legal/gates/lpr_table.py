"""
domains/legal/gates/lpr_table.py
================================
中国人民银行授权全国银行间同业拆借中心公布的一年期贷款市场报价利率 (1Y LPR) 历史基准表。
用于《最高人民法院关于审理民间借贷案件适用法律若干问题的规定》第二十五条
“合同成立时一年期LPR四倍”的确定性历史回溯查表。
"""

from __future__ import annotations

import re
from typing import Optional, Tuple

# 按生效日期升序排列：(生效日期 YYYY-MM-DD, 1年期 LPR 小数)
LPR_1Y_HISTORY: Tuple[Tuple[str, float], ...] = (
    ("2019-08-20", 0.0425),
    ("2019-09-20", 0.0420),
    ("2019-11-20", 0.0415),
    ("2020-02-20", 0.0405),
    ("2020-04-20", 0.0385),
    ("2021-12-20", 0.0380),
    ("2022-01-20", 0.0370),
    ("2022-08-22", 0.0365),
    ("2023-06-20", 0.0355),
    ("2023-08-21", 0.0345),
    ("2024-07-22", 0.0335),
    ("2024-10-21", 0.0310),
    ("2025-05-20", 0.0300),
)

_DATE_RE = re.compile(r"(\d{4})[年\-\./](\d{1,2})(?:[月\-\./](\d{1,2}))?")


def normalize_date_str(raw: Optional[str]) -> Optional[str]:
    """将常见中文或连字符日期（如 2023年5月、2023-5-1）规范化为 YYYY-MM-DD。"""
    if not raw:
        return None
    m = _DATE_RE.search(str(raw).strip())
    if not m:
        return None
    year = int(m.group(1))
    month = min(max(int(m.group(2)), 1), 12)
    day = min(max(int(m.group(3) or 28), 1), 28)
    return f"{year:04d}-{month:02d}-{day:02d}"


def get_lpr_for_date(contract_date: Optional[str] = None) -> Tuple[float, str]:
    """根据合同成立日期查询适用的 1 年期 LPR 利率及生效日期。

    - 若未提供日期或无法解析，返回最新一期 LPR。
    - 若早于 2019-08-20（LPR 改革起始日），返回首期基准 4.25%。
    - 否则返回生效日期 <= contract_date 的最近一期 LPR。
    """
    normalized = normalize_date_str(contract_date)
    if not normalized:
        effective_date, rate = LPR_1Y_HISTORY[-1]
        return rate, effective_date

    if normalized < LPR_1Y_HISTORY[0][0]:
        effective_date, rate = LPR_1Y_HISTORY[0]
        return rate, effective_date

    matched_date, matched_rate = LPR_1Y_HISTORY[0]
    for eff_date, rate in LPR_1Y_HISTORY:
        if eff_date <= normalized:
            matched_date, matched_rate = eff_date, rate
        else:
            break
    return matched_rate, matched_date
