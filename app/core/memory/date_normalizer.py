"""
app.core.memory.date_normalizer
===============================
Deterministic relative-to-absolute date annotator for memory & audit notes.
Prevents temporal drift when recalling memories across days/months/years.
"""

from __future__ import annotations

import datetime
import re
from typing import Optional, Tuple


def _shift_month(dt: datetime.datetime, months: int) -> Tuple[int, int]:
    year = dt.year
    month = dt.month + months
    while month <= 0:
        month += 12
        year -= 1
    while month > 12:
        month -= 12
        year += 1
    return year, month


def normalize_relative_dates(text: str, now: Optional[datetime.datetime] = None) -> str:
    """Annotate common Chinese relative date expressions with absolute dates.

    Idempotent: expressions already followed by `(YYYY...` are left untouched.
    Example: "上个月分解住院异常" -> "上个月(2026-11)分解住院异常"
    """
    if not text or not text.strip():
        return text

    ref = now or datetime.datetime.now()
    prev_y, prev_m = _shift_month(ref, -1)

    replacements = (
        (r"今天(?!\(\d{4})", f"今天({ref.strftime('%Y-%m-%d')})"),
        (r"昨天(?!\(\d{4})", f"昨天({(ref - datetime.timedelta(days=1)).strftime('%Y-%m-%d')})"),
        (r"前天(?!\(\d{4})", f"前天({(ref - datetime.timedelta(days=2)).strftime('%Y-%m-%d')})"),
        (r"本月(?!\(\d{4})", f"本月({ref.strftime('%Y-%m')})"),
        (r"上个月(?!\(\d{4})", f"上个月({prev_y:04d}-{prev_m:02d})"),
        (r"今年(?!\(\d{4})", f"今年({ref.year})"),
        (r"去年(?!\(\d{4})", f"去年({ref.year - 1})"),
    )

    result = text
    for pattern, repl in replacements:
        result = re.sub(pattern, repl, result)
    return result
