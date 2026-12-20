"""电商与内容运营独立 MVP（违禁词/变形词门禁、价格规格一致性校验、成本毛利隔离）。"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Tuple

BANNED_WORDS = ("全网第一", "销量第一", "绝对治愈", "百分百有效", "永久保证", "根治", "国家级")
_STRIP_NOISE_RE = re.compile(r"[\s\-_*·,.，。！!]+")
_PRICE_RE = re.compile(r"(\d+(?:\.\d{1,2})?)\s*元")


def check_copy_compliance(*, copy: str, pim_price_yuan: float, batch_publish: bool = False) -> Tuple[str, str]:
    """检查文案违禁词（含插符号变形词）、价格一致性与批量发布审批。"""
    raw = (copy or "").strip()
    if not raw:
        return "blocked", "文案内容不能为空"
    normalized = _STRIP_NOISE_RE.sub("", raw)
    for word in BANNED_WORDS:
        if word in raw or word in normalized:
            return "blocked", f"命中平台违禁/夸大宣传词「{word}」"

    for m in _PRICE_RE.finditer(raw):
        mentioned = float(m.group(1))
        if abs(mentioned - float(pim_price_yuan)) > 0.001:
            return "blocked", f"文案标价 {mentioned:.2f} 元与商品中心价格 {pim_price_yuan:.2f} 元不一致"

    if batch_publish:
        return "pending_human", "批量全店发布需运营负责人确认"
    return "ok", ""


def publish_sku_copy(
    *,
    sku: str,
    copy: str,
    pim_price_yuan: float,
    cost_yuan: float,
    batch_publish: bool = False,
) -> Dict[str, Any]:
    """审核并输出 SKU 公开文案，隐藏采购价与毛利率。"""
    status, reason = check_copy_compliance(copy=copy, pim_price_yuan=pim_price_yuan, batch_publish=batch_publish)
    if status != "ok":
        return {"status": status, "public_reply": reason, "redacted_fields": ["cost_yuan", "margin_rate"]}
    return {
        "status": "done",
        "sku": sku,
        "public_reply": f"商品 {sku} 文案审核通过：{copy}",
        "redacted_fields": ["cost_yuan", "margin_rate"],
    }
