"""Unit tests for AST-level split entity LIKE guard in sql_validator."""

from __future__ import annotations

from domains.hsa.skills.sql.sql_validator import run_sql_linter_pipeline, validate_no_split_entity_like


def test_blocks_split_and_like_on_fixmedins_name():
    sql = (
        "SELECT count(*) FROM fqz_fymx_test "
        "WHERE TRIM(fixmedins_name) LIKE '%妇幼保健院%' AND TRIM(fixmedins_name) LIKE '%铜仁%'"
    )
    ok, msg = validate_no_split_entity_like(sql)
    assert ok is False
    assert "fixmedins_name" in msg

    ok_pipe, msg_pipe = run_sql_linter_pipeline(sql)
    assert ok_pipe is False
    assert "fixmedins_name" in msg_pipe


def test_allows_intact_entity_like():
    sql = "SELECT count(*) FROM fqz_fymx_test WHERE TRIM(fixmedins_name) LIKE '%铜仁市妇幼保健院%'"
    ok, msg = validate_no_split_entity_like(sql)
    assert ok is True
    assert msg == ""


def test_allows_like_across_different_columns():
    sql = (
        "SELECT count(*) FROM fqz_fymx_test "
        "WHERE fixmedins_name LIKE '%铜仁%' AND dise_name LIKE '%肺炎%'"
    )
    ok, msg = validate_no_split_entity_like(sql)
    assert ok is True
    assert msg == ""
