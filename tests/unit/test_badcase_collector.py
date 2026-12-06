"""Unit tests for lightweight BadcaseCollector."""

import json
import pytest

from app.core.evaluation.badcase_collector import BadcaseCollector


@pytest.mark.unit
def test_badcase_collector_records_and_scrubs_pii(tmp_path):
    out_file = tmp_path / "badcases.jsonl"
    collector = BadcaseCollector(file_path=str(out_file))

    ok = collector.record(
        "ZERO_ROW_ENTITY_MISS",
        "查询哲觉镇卫生院 13812345678 的住院明细",
        session_id="sess_1",
        sql="SELECT * FROM t WHERE fixmedins_name = '哲觉镇卫生院'",
    )
    assert ok is True

    lines = out_file.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 1
    row = json.loads(lines[0])
    assert row["signal_type"] == "ZERO_ROW_ENTITY_MISS"
    assert "13812345678" not in row["question"]
    assert row["session_id"] == "sess_1"


@pytest.mark.unit
def test_badcase_collector_detects_repeated_question(tmp_path):
    out_file = tmp_path / "badcases.jsonl"
    collector = BadcaseCollector(file_path=str(out_file))

    # Different normalized intent -> should not record
    assert collector.check_and_record_repeated_question("查一下分解住院", "查一下重复收费") is False
    # Same normalized intent (polite wrapper stripped) -> should record
    assert collector.check_and_record_repeated_question("请帮我查一下分解住院", "分解住院", session_id="s2") is True

    lines = out_file.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 1
    assert json.loads(lines[0])["signal_type"] == "REPEATED_QUESTION"


@pytest.mark.unit
def test_badcase_collector_rejects_unknown_signal(tmp_path):
    collector = BadcaseCollector(file_path=str(tmp_path / "badcases.jsonl"))
    with pytest.raises(ValueError, match="Unsupported badcase signal"):
        collector.record("UNKNOWN_SIGNAL", "测试问题")


@pytest.mark.unit
@pytest.mark.asyncio
async def test_feedback_route_records_user_thumbs_down(monkeypatch, tmp_path):
    from app.api.routes.chat import FeedbackDTO, submit_feedback
    from app.core.container import ServiceProvider
    from app.core.evaluation import badcase_collector as bc_mod

    collector = bc_mod.BadcaseCollector(file_path=str(tmp_path / "badcases.jsonl"))
    monkeypatch.setattr(bc_mod, "badcase_collector", collector)
    fake_obs = type("_Obs", (), {"record_feedback": lambda *a, **kw: True})()
    monkeypatch.setattr(ServiceProvider, "resolve", lambda name: fake_obs if name == "observability" else None)

    res = await submit_feedback(FeedbackDTO(run_id="run_99", score=0.0, category="WRONG_AMOUNT", comment="金额少算了"))
    assert res["success"] is True
    lines = (tmp_path / "badcases.jsonl").read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 1
    assert json.loads(lines[0])["signal_type"] == "USER_THUMBS_DOWN"
