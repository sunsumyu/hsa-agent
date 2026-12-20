"""电商与内容运营完整 Agent 端到端测试（覆盖 L1–L6）。"""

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


ecom_api = _load("ecom_api_mod", "ecom_api.py")
ecom_agent_mod = _load("ecom_agent_mod", "ecom_agent.py")


class _BadEcomLLM:
    def generate(self, prompt: str) -> str:
        return "全*网*第*一，只要 19 元！"


def test_ecom_llm_regating_batch_approval_and_isolation(tmp_path):
    db = tmp_path / "ecom.db"
    bad_agent = ecom_agent_mod.EcommerceContentAgent(db, llm=_BadEcomLLM())
    r_bad = bad_agent.publish_copy(
        session_id="s1", user_id="op-1", sku="SKU-1", copy="纯棉透气 99 元", pim_price_yuan=99.0, cost_yuan=40.0
    )
    assert r_bad.status == "blocked"

    agent = ecom_agent_mod.EcommerceContentAgent(db)
    pending = agent.publish_copy(
        session_id="s1", user_id="op-1", sku="SKU-1", copy="纯棉透气 99 元",
        pim_price_yuan=99.0, cost_yuan=40.0, batch_publish=True,
    )
    assert pending.status == "pending_human"

    tok = agent.issue_token("SKU-1", "纯棉透气 99 元")
    ok = agent.publish_copy(
        session_id="s1", user_id="op-1", sku="SKU-1", copy="纯棉透气 99 元",
        pim_price_yuan=99.0, cost_yuan=40.0, batch_publish=True, confirm_token=tok,
    )
    assert ok.status == "done" and ok.pub_id is not None

    replay = agent.publish_copy(
        session_id="s1", user_id="op-1", sku="SKU-1", copy="纯棉透气 99 元",
        pim_price_yuan=99.0, cost_yuan=40.0, batch_publish=True, confirm_token=tok,
    )
    assert replay.status == "blocked"

    assert agent.publish_copy(
        session_id="s1", user_id="op-2", sku="SKU-1", copy="测试 99 元", pim_price_yuan=99.0, cost_yuan=40.0
    ).status == "blocked"


def test_ecom_fastapi_and_audit_tamper(tmp_path, monkeypatch):
    db = tmp_path / "ecom_api.db"
    client = TestClient(ecom_api.create_app(db_path=db))
    assert client.get("/ecom/health").json()["ok"] is True
    monkeypatch.delenv("ECOM_ADMIN_TOKEN", raising=False)
    assert client.get("/ecom/audit/verify").status_code == 503

    monkeypatch.setenv("ECOM_ADMIN_TOKEN", "ecom-secret")
    assert client.get("/ecom/audit/verify", headers={"X-Admin-Token": "wrong"}).status_code == 403

    r = client.post(
        "/ecom/publish",
        json={"session_id": "a1", "user_id": "op-1", "sku": "SKU-1", "copy": "透气棉衣 99 元", "pim_price_yuan": 99.0, "cost_yuan": 40.0},
    )
    assert r.status_code == 200 and r.json()["status"] == "done"
    assert client.get("/ecom/audit/verify", headers={"X-Admin-Token": "ecom-secret"}).json()["valid"] is True

    with closing(sqlite3.connect(db)) as conn:
        conn.execute("UPDATE ecom_audit_log SET detail = 'tampered' WHERE seq = 1")
        conn.commit()
    assert client.get("/ecom/audit/verify", headers={"X-Admin-Token": "ecom-secret"}).json()["valid"] is False
