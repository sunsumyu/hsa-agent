"""人力资源（HR）完整 Agent 端到端测试（覆盖 L1–L6）。"""

from __future__ import annotations

import importlib.util
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

from fastapi.testclient import TestClient

HERE = Path(__file__).resolve().parent


def _load(alias: str, filename: str):
    if alias in sys.modules:
        return sys.modules[alias]
    spec = importlib.util.spec_from_file_location(alias, HERE / filename)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[alias] = mod
    spec.loader.exec_module(mod)
    return mod


hr_api = _load("hr_api_mod", "hr_api.py")
hr_agent_mod = _load("hr_agent_mod", "hr_agent.py")


class _LeakyHRLLM:
    def generate(self, prompt: str) -> str:
        return "联系候选人请拨打 13900001111，身份证 110101199202021234。"


def test_hr_agent_multiturn_policy_screening_pii_and_isolation(tmp_path):
    db = tmp_path / "hr.db"
    agent = hr_agent_mod.HRAgent(db, llm=_LeakyHRLLM())

    # 记住会话中的现行制度版本
    p1 = agent.handle_message(session_id="s1", user_id="hr-1", message="请问年假几天？", policy_version="2026-v1")
    assert p1.status == "done" and "13900001111" not in p1.public_reply and "110101199202021234" not in p1.public_reply

    # 下一轮无需重传版本
    p2 = agent.handle_message(session_id="s1", user_id="hr-1", message="加班要怎么审批？")
    assert p2.status == "done"

    # 反歧视拦截
    bad = agent.handle_message(
        session_id="s1", user_id="hr-1", message="筛选 30岁以下 不要大龄",
        candidate_name="甲", candidate_skills={"Python"}, required_skills={"Python"},
    )
    assert bad.status == "blocked"

    # 跨 HR 会话隔离
    assert agent.handle_message(session_id="s1", user_id="hr-2", message="年假").status == "blocked"


def test_hr_fastapi_and_audit_tamper(tmp_path, monkeypatch):
    db = tmp_path / "hr_api.db"
    client = TestClient(hr_api.create_app(db_path=db))

    assert client.get("/hr/health").json()["ok"] is True
    monkeypatch.delenv("HR_ADMIN_TOKEN", raising=False)
    assert client.get("/hr/audit/verify").status_code == 503

    monkeypatch.setenv("HR_ADMIN_TOKEN", "hr-secret")
    assert client.get("/hr/audit/verify", headers={"X-Admin-Token": "wrong"}).status_code == 403

    r = client.post(
        "/hr/chat",
        json={
            "session_id": "a1", "user_id": "hr-1", "message": "熟悉 Python",
            "candidate_name": "候选人甲", "candidate_skills": ["Python"], "required_skills": ["Python"],
            "note": "手机 13812345678",
        },
    )
    assert r.status_code == 200 and r.json()["status"] == "done" and "13812345678" not in r.json()["public_reply"]
    assert client.get("/hr/audit/verify", headers={"X-Admin-Token": "hr-secret"}).json()["valid"] is True

    with closing(sqlite3.connect(db)) as conn:
        conn.execute("UPDATE hr_audit_log SET detail = 'tampered' WHERE seq = 1")
        conn.commit()
    assert client.get("/hr/audit/verify", headers={"X-Admin-Token": "hr-secret"}).json()["valid"] is False
