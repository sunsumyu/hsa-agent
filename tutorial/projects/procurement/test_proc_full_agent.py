"""采购与供应链完整 Agent 端到端测试（覆盖 L1–L6）。"""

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


proc_api = _load("proc_api_mod", "proc_api.py")
proc_agent_mod = _load("proc_agent_mod", "proc_agent.py")
proc_rules = _load("proc_service_mvp", "procurement_service.py")


class _LeakyProcLLM:
    def generate(self, prompt: str) -> str:
        return "已下单，参考竞品供应商B报价 195000。"


def test_proc_approval_replay_isolation_and_competitor_scrub(tmp_path):
    db = tmp_path / "proc.db"
    agent = proc_agent_mod.ProcurementAgent(db, llm=_LeakyProcLLM())
    vendor = proc_rules.VendorProfile("V1", "示例供应商A")

    pending = agent.submit_purchase_order(
        session_id="s1", user_id="buyer-1", vendor=vendor, qty=100, unit_price_cents=150000,
        competitor_quotes={"供应商B": 195000},
    )
    assert pending.status == "pending_human"
    assert "供应商B" not in pending.public_reply and "195000" not in pending.public_reply

    tok = agent.issue_token("V1", 100, 150000)
    ok = agent.submit_purchase_order(
        session_id="s1", user_id="buyer-1", vendor=vendor, qty=100, unit_price_cents=150000,
        competitor_quotes={"供应商B": 195000}, confirm_token=tok,
    )
    assert ok.status == "done" and ok.po_id is not None

    replay = agent.submit_purchase_order(
        session_id="s1", user_id="buyer-1", vendor=vendor, qty=100, unit_price_cents=150000, confirm_token=tok,
    )
    assert replay.status == "blocked"

    assert agent.submit_purchase_order(
        session_id="s1", user_id="buyer-2", vendor=vendor, qty=1, unit_price_cents=100,
    ).status == "blocked"


def test_proc_fastapi_and_audit_tamper(tmp_path, monkeypatch):
    db = tmp_path / "proc_api.db"
    client = TestClient(proc_api.create_app(db_path=db))
    assert client.get("/proc/health").json()["ok"] is True
    monkeypatch.delenv("PROC_ADMIN_TOKEN", raising=False)
    assert client.get("/proc/audit/verify").status_code == 503

    monkeypatch.setenv("PROC_ADMIN_TOKEN", "proc-secret")
    assert client.get("/proc/audit/verify", headers={"X-Admin-Token": "wrong"}).status_code == 403

    r = client.post(
        "/proc/orders",
        json={"session_id": "a1", "user_id": "buyer-1", "vendor_id": "V1", "vendor_name": "供应商A", "qty": 10, "unit_price_cents": 2000},
    )
    assert r.status_code == 200 and r.json()["status"] == "done"
    assert client.get("/proc/audit/verify", headers={"X-Admin-Token": "proc-secret"}).json()["valid"] is True

    with closing(sqlite3.connect(db)) as conn:
        conn.execute("UPDATE proc_audit_log SET detail = 'tampered' WHERE seq = 1")
        conn.commit()
    assert client.get("/proc/audit/verify", headers={"X-Admin-Token": "proc-secret"}).json()["valid"] is False
