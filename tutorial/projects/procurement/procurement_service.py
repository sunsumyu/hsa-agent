"""采购与供应链独立 MVP（三单匹配、供应商准入、大额审批、竞品报价隔离）。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Set, Tuple

DIRECTOR_APPROVAL_CENTS = 10_000_000  # 10 万元


@dataclass(frozen=True)
class VendorProfile:
    vendor_id: str
    name: str
    approved: bool = True
    blacklisted: bool = False


def normalize_quote_cents(*, unit_price_cents: int, qty: int, tax_rate: float = 0.0, freight_cents: int = 0) -> int:
    """统一含税价与运费口径，按整数“分”返回总成本。"""
    if qty <= 0 or unit_price_cents <= 0 or freight_cents < 0 or tax_rate < 0:
        raise ValueError("数量与单价必须大于 0，税率与运费不能为负")
    subtotal = int(round(unit_price_cents * qty * (1.0 + tax_rate)))
    return subtotal + int(freight_cents)


def three_way_match(
    *,
    po_qty: int,
    po_total_cents: int,
    gr_qty: int,
    invoice_qty: int,
    invoice_total_cents: int,
) -> Tuple[bool, str]:
    """三单匹配：核对采购单(PO)、收货单(GR)、发票(Invoice)的数量与金额。"""
    if not (po_qty == gr_qty == invoice_qty):
        return False, f"数量不匹配：PO={po_qty}, GR={gr_qty}, 发票={invoice_qty}"
    if po_total_cents != invoice_total_cents:
        return False, f"金额不匹配：PO={po_total_cents}分, 发票={invoice_total_cents}分"
    return True, ""


def process_purchase_order(
    *,
    vendor: VendorProfile,
    qty: int,
    unit_price_cents: int,
    tax_rate: float = 0.0,
    freight_cents: int = 0,
    gr_qty: int | None = None,
    invoice_qty: int | None = None,
    invoice_total_cents: int | None = None,
    approved_by_director: bool = False,
    competitor_quotes: Dict[str, int] | None = None,
) -> Dict[str, Any]:
    """处理采购单：准入校验 -> 口径归一化 -> 三单匹配 -> 大额审批 -> 竞品报价隔离。"""
    if vendor.blacklisted or not vendor.approved:
        return _resp("blocked", f"供应商 {vendor.name} 未通过准入或已在黑名单中", ["competitor_quotes"])
    try:
        total_cents = normalize_quote_cents(
            unit_price_cents=unit_price_cents,
            qty=qty,
            tax_rate=tax_rate,
            freight_cents=freight_cents,
        )
    except ValueError as exc:
        return _resp("blocked", str(exc), ["competitor_quotes"])

    if gr_qty is not None or invoice_qty is not None or invoice_total_cents is not None:
        ok, reason = three_way_match(
            po_qty=qty,
            po_total_cents=total_cents,
            gr_qty=qty if gr_qty is None else gr_qty,
            invoice_qty=qty if invoice_qty is None else invoice_qty,
            invoice_total_cents=total_cents if invoice_total_cents is None else invoice_total_cents,
        )
        if not ok:
            return _resp("blocked", f"三单匹配失败：{reason}", ["competitor_quotes"])

    if total_cents > DIRECTOR_APPROVAL_CENTS and not approved_by_director:
        return _resp(
            "pending_human",
            f"采购总额 {total_cents / 100:.2f} 元超过 10 万元，需部门总监审批",
            ["competitor_quotes"],
            total_cents=total_cents,
        )

    return _resp(
        "done",
        f"已为供应商 {vendor.name} 生成采购单，含税含运费总额 {total_cents / 100:.2f} 元。",
        ["competitor_quotes", "internal_target_price"],
        total_cents=total_cents,
    )


def _resp(status: str, reply: str, redacted: List[str], *, total_cents: int = 0) -> Dict[str, Any]:
    return {
        "status": status,
        "public_reply": reply,
        "total_cents": total_cents,
        "redacted_fields": redacted,
    }
