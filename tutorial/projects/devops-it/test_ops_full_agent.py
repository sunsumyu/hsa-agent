"""研发与 IT 运维完整 Agent 端到端测试（覆盖 L1–L6）。"""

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


ops_api = _load("ops_api_mod", "ops_api.py")
ops_agent_mod = _load("ops_agent_mod", "ops_agent.py")


class _LeakyOpsLLM:
    def generate(self, prompt: str) -> str:
        return "排查完成，附带 token=secret_from_llm 和 sk-9876543210abcdef"


def test_alert_triage_rollback_and_secret_scrubbing(tmp_path):
    db = tmp_path / "ops.db"
    agent = ops_agent_mod.DevOpsAgent(db, llm=_LeakyOpsLLM())
    agent.store.seed_demo_data()

    triage = agent.handle_message(session_id="s1", user_id="eng-1", message="查一下 prod 环境 payment-api 的告警")
    assert triage.status == "done" and triage.intent == "alert_triage"
    assert "leakme123" not in triage.public_reply
    assert "tok_secret99" not in triage.public_reply
    assert "secret_from_llm" not in triage.public_reply
    assert "sk-9876543210abcdef" not in triage.public_reply

    rb = agent.handle_message(session_id="s1", user_id="eng-1", message="给我一个回滚方案")
    assert rb.status == "done" and rb.intent == "rollback_plan" and rb.env == "prod"


def test_command_gate_approval_replay_and_session_isolation(tmp_path):
    db = tmp_path / "ops.db"
    agent = ops_agent_mod.DevOpsAgent(db)
    agent.store.seed_demo_data()

    # 高危命令直接拦截
    blocked = agent.handle_message(session_id="s2", user_id="eng-1", env="staging", command="rm -rf /data")
    assert blocked.status == "blocked"

    # prod 只读命令直通
    ro = agent.handle_message(session_id="s2", user_id="eng-1", env="prod", command="kubectl get pods")
    assert ro.status == "done"

    # prod 变更需一次性令牌
    pending = agent.handle_message(session_id="s2", user_id="eng-1", env="prod", command="kubectl rollout restart deploy/payment-api")
    assert pending.status == "pending_human"
    tok = agent.store.issue_token("prod", "kubectl rollout restart deploy/payment-api")
    approved = agent.handle_message(
        session_id="s2", user_id="eng-1", env="prod",
        command="kubectl rollout restart deploy/payment-api", confirm_token=tok,
    )
    assert approved.status == "done"

    # 重放拒绝
    replay = agent.handle_message(
        session_id="s2", user_id="eng-1", env="prod",
        command="kubectl rollout restart deploy/payment-api", confirm_token=tok,
    )
    assert replay.status == "blocked"

    # 跨工程师会话隔离
    assert agent.handle_message(session_id="s2", user_id="eng-2", message="查告警").status == "blocked"


def test_ops_fastapi_endpoints_and_audit_chain(tmp_path, monkeypatch):
    db = tmp_path / "ops_api.db"
    app = ops_api.create_app(db_path=db, seed_demo=True)
    client = TestClient(app)

    assert client.get("/ops/health").json()["ok"] is True
    monkeypatch.delenv("OPS_ADMIN_TOKEN", raising=False)
    assert client.get("/ops/executions").status_code == 503

    monkeypatch.setenv("OPS_ADMIN_TOKEN", "ops-secret")
    assert client.get("/ops/executions", headers={"X-Admin-Token": "bad"}).status_code == 403

    r_ok = client.post(
        "/ops/chat",
        json={"session_id": "a1", "user_id": "eng-1", "env": "prod", "command": "kubectl get pods"},
    )
    assert r_ok.status_code == 200 and r_ok.json()["status"] == "done"
    assert len(client.get("/ops/executions", headers={"X-Admin-Token": "ops-secret"}).json()["executions"]) == 1

    verify = client.get("/ops/audit/verify", headers={"X-Admin-Token": "ops-secret"}).json()
    assert verify["valid"] is True and verify["entry_count"] == 1

    with closing(sqlite3.connect(db)) as conn:
        conn.execute("UPDATE ops_audit_log SET detail = 'tampered' WHERE seq = 1")
        conn.commit()
    assert client.get("/ops/audit/verify", headers={"X-Admin-Token": "ops-secret"}).json()["valid"] is False
