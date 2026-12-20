"""`finance-audit` 完整闭环测试：规则引擎、差异挂起、哈希链防篡改与出口脱敏。"""

from __future__ import annotations

import importlib.util
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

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


audit_log = _load("finance_audit_log", "audit_log.py")
service = _load("finance_audit_service", "service.py")


def test_clean_batch_reconciles_and_records_hash_chain(tmp_path):
    db = tmp_path / "finance.db"
    rows = [
        {"invoice_id": "F1", "kind": "detail", "cents": "1400", "title": "示例科技有限公司", "category": "travel", "approval_ref": "AP-100"},
        {"invoice_id": "F1", "kind": "detail", "cents": "1400", "title": "示例科技有限公司", "category": "travel", "approval_ref": "AP-100"},
        {"invoice_id": "F2", "kind": "detail", "cents": "700", "title": "示例科技有限公司", "category": "office"},
        {"invoice_id": "SUM", "kind": "summary", "cents": "2100"},
    ]
    res = service.reconcile_expense_batch(batch_id="B-1", rows=rows, db_path=db)
    assert res["status"] == "done"
    assert res["invoice_count"] == 2
    assert res["total_cents"] == 2100
    assert "21.00 元" in res["public_reply"]
    assert "raw_rows" in res["redacted_fields"]
    assert audit_log.verify_audit_chain(db) == (True, 1)


def test_wrong_invoice_title_is_blocked(tmp_path):
    db = tmp_path / "finance.db"
    rows = [{"invoice_id": "F1", "kind": "detail", "cents": "1000", "title": "别家公司"}]
    res = service.reconcile_expense_batch(batch_id="B-2", rows=rows, db_path=db)
    assert res["status"] == "blocked"
    assert any("抬头不符" in msg for msg in res["blocked_items"])


def test_travel_without_approval_and_over_limit_go_pending_human(tmp_path):
    db = tmp_path / "finance.db"
    rows = [
        {"invoice_id": "F1", "kind": "detail", "cents": "2000", "category": "travel", "approval_ref": ""},
        {"invoice_id": "F2", "kind": "detail", "cents": "600000", "category": "office"},
    ]
    res = service.reconcile_expense_batch(batch_id="B-3", rows=rows, db_path=db)
    assert res["status"] == "pending_human"
    assert len(res["pending_items"]) == 2


def test_audit_chain_detects_tampering(tmp_path):
    db = tmp_path / "finance.db"
    audit_log.append_audit_entry(db, "B-1", "done", "合计 21.00 元")
    audit_log.append_audit_entry(db, "B-2", "blocked", "抬头不符")
    assert audit_log.verify_audit_chain(db) == (True, 2)

    with closing(sqlite3.connect(db)) as conn:
        conn.execute("UPDATE audit_chain SET summary = '合计 9999.00 元' WHERE batch_id = 'B-1'")
        conn.commit()
    assert audit_log.verify_audit_chain(db) == (False, 2)
