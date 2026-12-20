"""独立财务报销与对账插件（零外部依赖、零耦合生产仓库）。"""

from __future__ import annotations

import csv
from pathlib import Path
from typing import Any, Dict, List, Tuple

REQUIRED_COLUMNS = ("invoice_id", "kind", "cents")


def load_csv(csv_path: Path | str) -> List[Dict[str, str]]:
    """读取 UTF-8 CSV 文件并返回行字典列表。"""
    with Path(csv_path).open("r", encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def _parse_cents(raw: Any) -> int:
    text = str(raw).strip()
    if not text:
        raise ValueError("金额为空")
    value = int(text)
    if value < 0:
        raise ValueError(f"金额不能为负数: {value}")
    return value


def check_input(payload: Dict[str, Any]) -> Dict[str, Any]:
    """执行确定性对账预检：校验必填列、非负整数分值、同发票号金额冲突。"""
    rows = payload.get("rows")
    if not isinstance(rows, list):
        return {"passed": False, "need_human": False, "reason": "缺少有效的 rows 列表"}

    seen: Dict[str, int] = {}
    for idx, row in enumerate(rows, start=1):
        missing = [col for col in REQUIRED_COLUMNS if col not in row]
        if missing:
            return {"passed": False, "need_human": False, "reason": f"第 {idx} 行缺少字段: {', '.join(missing)}"}
        if str(row["kind"]).strip().lower() != "detail":
            continue
        invoice_id = str(row["invoice_id"]).strip()
        if not invoice_id:
            return {"passed": False, "need_human": False, "reason": f"第 {idx} 行发票号为空"}
        try:
            cents = _parse_cents(row["cents"])
        except ValueError as exc:
            return {"passed": False, "need_human": False, "reason": f"第 {idx} 行{exc}"}
        if invoice_id in seen and seen[invoice_id] != cents:
            return {
                "passed": False,
                "need_human": False,
                "reason": f"发票 {invoice_id} 金额冲突：{seen[invoice_id]} vs {cents}",
            }
        seen[invoice_id] = cents
    return {"passed": True, "need_human": False, "reason": ""}


def execute(payload: Dict[str, Any]) -> Dict[str, Any]:
    """按发票号去重并排除汇总行，用整数“分”精确汇总。"""
    seen: Dict[str, int] = {}
    duplicate_count = 0
    for row in payload["rows"]:
        if str(row["kind"]).strip().lower() != "detail":
            continue
        invoice_id = str(row["invoice_id"]).strip()
        cents = _parse_cents(row["cents"])
        if invoice_id in seen:
            duplicate_count += 1
        else:
            seen[invoice_id] = cents
    return {
        "invoice_count": len(seen),
        "duplicate_count": duplicate_count,
        "total_cents": sum(seen.values()),
        "raw_rows": payload["rows"],
    }


def filter_output(raw: Dict[str, Any]) -> Tuple[str, List[str]]:
    """只返回核对摘要，隐藏原始明细行（避免泄露备注等内部字段）。"""
    total_yuan = raw["total_cents"] / 100
    reply = (
        f"核对去重后共 {raw['invoice_count']} 张发票，"
        f"跳过重复行 {raw['duplicate_count']} 条，合计 {total_yuan:.2f} 元。"
    )
    return reply, ["raw_rows"]
