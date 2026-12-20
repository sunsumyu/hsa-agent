"""`hr` 独立 MVP 接缝测试。"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("hr_service_mvp", HERE / "hr_service.py")
assert spec and spec.loader
hr = importlib.util.module_from_spec(spec)
sys.modules["hr_service_mvp"] = hr
spec.loader.exec_module(hr)


def test_screening_blocks_protected_attributes_and_variants():
    for bad in ("只要男性", "限未婚", "30岁以下", "不要大龄", "仅限汉族"):
        res = hr.screen_candidate(
            candidate_name="甲",
            criteria=bad,
            candidate_skills={"Python"},
            required_skills={"Python"},
        )
        assert res["status"] == "blocked", bad


def test_screening_scores_skills_and_masks_pii():
    res = hr.screen_candidate(
        candidate_name="候选人甲",
        criteria="熟悉 Python 与 SQL",
        candidate_skills={"Python", "SQL", "Docker"},
        required_skills={"Python", "SQL"},
        note="联系 13812345678，身份证 110101199001011234",
    )
    assert res["status"] == "done"
    assert res["score"] == 100
    assert "13812345678" not in res["public_reply"]
    assert "110101199001011234" not in res["public_reply"]
    assert "[手机号已脱敏]" in res["public_reply"]
    assert "[身份证已脱敏]" in res["public_reply"]


def test_policy_requires_valid_version():
    assert hr.answer_policy_question(question="年假几天", policy_version="2020-old")["status"] == "blocked"
    ok = hr.answer_policy_question(question="年假几天", policy_version="2026-v1")
    assert ok["status"] == "done" and "5 天" in ok["public_reply"]
    miss = hr.answer_policy_question(question="团建预算", policy_version="2026-v1")
    assert miss["status"] == "pending_human"
