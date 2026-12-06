"""Unit tests for relative-to-absolute date normalization."""

import datetime
import pytest

from app.core.memory.date_normalizer import normalize_relative_dates


@pytest.mark.unit
def test_normalize_relative_dates_annotates_chinese_expressions():
    ref = datetime.datetime(2026, 12, 5, 18, 0, 0)
    text = "上个月分解住院异常，昨天复核，今年累计超标。"
    out = normalize_relative_dates(text, now=ref)
    assert "上个月(2026-11)" in out
    assert "昨天(2026-12-04)" in out
    assert "今年(2026)" in out


@pytest.mark.unit
def test_normalize_relative_dates_is_idempotent():
    ref = datetime.datetime(2026, 1, 5, 10, 0, 0)
    first = normalize_relative_dates("上个月和去年数据", now=ref)
    second = normalize_relative_dates(first, now=ref)
    assert first == "上个月(2025-12)和去年(2025)数据"
    assert second == first
