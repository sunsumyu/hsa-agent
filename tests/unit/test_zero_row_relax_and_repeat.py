"""Unit tests for zero-row entity relaxation and repeated-question tracking."""

import pytest

from app.api.chat_stream_coordinator import ChatStreamCoordinator
from domains.hsa.skills.sql.sql_execution_pipeline import _relax_entity_eq_to_like


@pytest.mark.unit
def test_relax_entity_eq_to_like_rewrites_name_equality():
    sql = "SELECT count() FROM fqz_fymx_test WHERE fixmedins_name = '哲觉镇卫生院' AND fee_amt > 0"
    relaxed = _relax_entity_eq_to_like(sql)
    assert relaxed is not None
    assert "LIKE '%哲觉镇卫生院%'" in relaxed
    assert "fee_amt > 0" in relaxed


@pytest.mark.unit
def test_relax_entity_eq_to_like_skips_non_entity_columns():
    sql = "SELECT count() FROM fqz_fymx_test WHERE psn_no = '123456'"
    assert _relax_entity_eq_to_like(sql) is None


@pytest.mark.unit
def test_chat_stream_coordinator_tracks_repeated_question(monkeypatch, tmp_path):
    from app.core.evaluation import badcase_collector as bc_mod

    collector = bc_mod.BadcaseCollector(file_path=str(tmp_path / "badcases.jsonl"))
    monkeypatch.setattr(bc_mod, "badcase_collector", collector)

    coord = ChatStreamCoordinator()
    coord._track_repeated_question("sess_r", "查一下分解住院")
    coord._track_repeated_question("sess_r", "请帮我查一下分解住院")

    lines = (tmp_path / "badcases.jsonl").read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 1
