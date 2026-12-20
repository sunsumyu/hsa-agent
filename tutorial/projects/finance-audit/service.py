"""财务报销与对账独立编排层：串联口径校验、合规规则、精确对账、哈希链留痕与出口脱敏。"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from typing import Any, Dict, List

HERE = Path(__file__).resolve().parent


def _load_sibling(alias: str, filename: str):
    if alias in sys.modules:
        return sys.modules[alias]
    spec = importlib.util.spec_from_file_location(alias, HERE / filename)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[alias] = mod
    spec.loader.exec_module(mod)
    return mod


audit_log = _load_sibling("finance_audit_log", "audit_log.py")
base_plugin = _load_sibling("finance_audit_plugin", "plugin.py")
rules = _load_sibling("finance_audit_rules", "rules.py")


def reconcile_expense_batch(
    *,
    batch_id: str,
    rows: List[Dict[str, Any]],
    db_path: Path | str,
    expected_title: str = rules.EXPECTED_TITLE,
) -> Dict[str, Any]:
    """处理一批报销明细：排除汇总行 -> 冲突校验 -> 合规规则 -> 精确对账 -> 写哈希链审计日志。"""
    gate = base_plugin.check_input({"rows": rows})
    if not gate["passed"]:
        summary = f"对账阻断：{gate['reason']}"
        audit_hash = audit_log.append_audit_entry(db_path, batch_id, "blocked", summary)
        return {
            "status": "blocked",
            "public_reply": summary,
            "pending_items": [],
            "blocked_items": [gate["reason"]],
            "audit_hash": audit_hash,
            "redacted_fields": ["raw_rows"],
        }

    blocked_items: List[str] = []
    pending_items: List[str] = []
    for row in rows:
        if str(row.get("kind")).strip().lower() != "detail":
            continue
        r_status, r_reason = rules.check_expense_rule(row, expected_title=expected_title)
        if r_status == "blocked":
            blocked_items.append(r_reason)
        elif r_status == "pending_human":
            pending_items.append(r_reason)

    if blocked_items:
        summary = f"报销批次 {batch_id} 存在 {len(blocked_items)} 项合规违规，已阻断入账。"
        audit_hash = audit_log.append_audit_entry(db_path, batch_id, "blocked", summary)
        return {
            "status": "blocked",
            "public_reply": summary,
            "pending_items": pending_items,
            "blocked_items": blocked_items,
            "audit_hash": audit_hash,
            "redacted_fields": ["raw_rows"],
        }

    if pending_items:
        summary = f"报销批次 {batch_id} 有 {len(pending_items)} 项待财务人工复核。"
        audit_hash = audit_log.append_audit_entry(db_path, batch_id, "pending_human", summary)
        return {
            "status": "pending_human",
            "public_reply": summary,
            "pending_items": pending_items,
            "blocked_items": [],
            "audit_hash": audit_hash,
            "redacted_fields": ["raw_rows"],
        }

    raw = base_plugin.execute({"rows": rows})
    reply, redacted = base_plugin.filter_output(raw)
    audit_hash = audit_log.append_audit_entry(db_path, batch_id, "done", reply)
    return {
        "status": "done",
        "public_reply": reply,
        "invoice_count": raw["invoice_count"],
        "total_cents": raw["total_cents"],
        "pending_items": [],
        "blocked_items": [],
        "audit_hash": audit_hash,
        "redacted_fields": redacted,
    }
