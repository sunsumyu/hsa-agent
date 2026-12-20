"""财务报销与对账独立插件测试（只测公开接缝：CSV 加载、check_input、execute、filter_output）。"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


plugin = _load_module("finance_audit_plugin", HERE / "plugin.py")
cli = _load_module("finance_audit_cli", HERE / "cli.py")


def test_sample_csv_deduplicates_and_excludes_summary():
    rows = plugin.load_csv(HERE / "data" / "sample.csv")
    gate = plugin.check_input({"rows": rows})
    assert gate["passed"] is True
    raw = plugin.execute({"rows": rows})
    reply, redacted = plugin.filter_output(raw)
    assert "3 张发票" in reply
    assert "32.20 元" in reply
    assert "raw_rows" in redacted
    assert "差旅车票" not in reply


def test_conflicting_invoice_amount_is_blocked():
    rows = [
        {"invoice_id": "F-1", "kind": "detail", "cents": "1000"},
        {"invoice_id": "F-1", "kind": "detail", "cents": "2000"},
    ]
    gate = plugin.check_input({"rows": rows})
    assert gate["passed"] is False
    assert gate["need_human"] is False
    assert "F-1" in gate["reason"]


def test_missing_columns_and_negative_amount_are_blocked():
    assert plugin.check_input({"rows": [{"invoice_id": "F-1"}]} )["passed"] is False
    assert plugin.check_input({"rows": [{"invoice_id": "F-1", "kind": "detail", "cents": "-5"}]} )["passed"] is False


def test_empty_detail_rows_is_zero_baseline():
    rows = [{"invoice_id": "TOTAL", "kind": "summary", "cents": "9999"}]
    assert plugin.check_input({"rows": rows})["passed"] is True
    raw = plugin.execute({"rows": rows})
    reply, _ = plugin.filter_output(raw)
    assert "0 张发票" in reply and "0.00 元" in reply


def test_cli_exit_codes(tmp_path, capsys):
    assert cli.main([str(HERE / "data" / "sample.csv")]) == 0
    assert "32.20 元" in capsys.readouterr().out

    bad_csv = tmp_path / "conflict.csv"
    bad_csv.write_text("invoice_id,kind,cents\nF-1,detail,100\nF-1,detail,200\n", encoding="utf-8")
    assert cli.main([str(bad_csv)]) == 1
    assert "已拦截" in capsys.readouterr().out
