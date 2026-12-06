"""Unit tests for timestamp + confidence weighted conflict arbitration."""

import datetime
import pytest

from app.core.memory.base import MemoryItem
from app.core.memory.conflict_arbiter import memory_conflict_arbiter


@pytest.mark.unit
def test_high_confidence_fact_resists_same_day_low_confidence_noise():
    now = datetime.datetime(2026, 12, 6, 2, 0, 0)
    items = [
        MemoryItem(
            content="某医院骨科纳入重点监控",
            memory_type="semantic",
            timestamp=now - datetime.timedelta(minutes=30),
            metadata={"entity": "某医院", "attribute": "MONITOR", "polarity": "POSITIVE", "confidence": 0.95},
        ),
        MemoryItem(
            content="某医院骨科无需重点监控",
            memory_type="semantic",
            timestamp=now,
            metadata={"entity": "某医院", "attribute": "MONITOR", "polarity": "NEGATIVE", "source": "llm_inferred"},
        ),
    ]
    survived = memory_conflict_arbiter.resolve_memory_items(items)
    assert len(survived) == 1
    assert survived[0].content == "某医院骨科纳入重点监控"


@pytest.mark.unit
def test_recent_medium_confidence_overrides_90_day_old_fact():
    now = datetime.datetime(2026, 12, 6, 2, 0, 0)
    items = [
        MemoryItem(
            content="旧规则：阈值 1000 元",
            memory_type="semantic",
            timestamp=now - datetime.timedelta(days=90),
            metadata={"entity": "GLOBAL", "attribute": "THRESHOLD_AMOUNT", "polarity": "NEUTRAL", "confidence": 1.0},
        ),
        MemoryItem(
            content="新规则：阈值 500 元",
            memory_type="semantic",
            timestamp=now,
            metadata={"entity": "GLOBAL", "attribute": "THRESHOLD_AMOUNT", "polarity": "NEUTRAL", "confidence": 0.6},
        ),
    ]
    survived = memory_conflict_arbiter.resolve_memory_items(items)
    assert len(survived) == 1
    assert survived[0].content == "新规则：阈值 500 元"
