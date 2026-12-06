"""Unit tests for field-level SSoT StateWriteGuard."""

import pytest

from app.core.state_governance import (
    NODE_WRITE_ALLOWLIST,
    StateWriteViolationError,
    guard_state_patch,
)


@pytest.mark.unit
def test_reporter_cannot_overwrite_upstream_sql_or_raw_data():
    dirty_patch = {
        "structured_report": "最终报告",
        "sql_query": "SELECT 999",
        "raw_data": "伪造数据",
    }

    with pytest.raises(StateWriteViolationError, match="REPORTER"):
        guard_state_patch("REPORTER", dirty_patch, strict=True)

    sanitized = guard_state_patch("REPORTER", dirty_patch, strict=False)
    assert sanitized == {"structured_report": "最终报告"}


@pytest.mark.unit
def test_sqlexec_can_write_evidence_fields():
    patch = {"sql_query": "SELECT 1", "raw_data": "[{'c': 1}]", "sql_validated": True}
    assert guard_state_patch("SQLEXEC", patch, strict=True) == patch


@pytest.mark.unit
def test_allowlist_covers_core_hsa_nodes():
    for node in ("ALIGNER", "PLANNER", "SQLEXEC", "MULTI_AGENT_HUB", "CRITIC", "CONSOLIDATOR", "REPORTER", "HUMAN_APPROVAL"):
        assert node in NODE_WRITE_ALLOWLIST
