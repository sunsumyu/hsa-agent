"""前 5 个业务领域插件：客服、销售、研发运维、财务审计、法务合规。"""

from __future__ import annotations

from typing import Any, Dict, List, Tuple

from .core import DomainPlugin, GateResult


# ── 1. 客服与售后 ──────────────────────────────────────────
def _cs_check(p: Dict[str, Any]) -> GateResult:
    amount = float(p.get("refund_cents", 0))
    if amount < 0:
        return GateResult(False, "退款金额不能为负数")
    if amount > 50000:
        return GateResult(False, "退款超过 500 元，需人工客服审批", need_human=True)
    return GateResult(True)


def _cs_exec(p: Dict[str, Any]) -> Dict[str, Any]:
    yuan = float(p["refund_cents"]) / 100
    return {
        "order_id": p["order_id"],
        "yuan": yuan,
        "internal_note": "系统自动放行，毛利损失 12 元",
        "risk_tag": "low_risk_user",
    }


def _cs_filter(r: Dict[str, Any]) -> Tuple[str, List[str]]:
    return f"订单 {r['order_id']} 已发起退款 {r['yuan']:.2f} 元。", ["internal_note", "risk_tag"]


# ── 2. 销售与营销（CRM） ───────────────────────────────────
def _crm_check(p: Dict[str, Any]) -> GateResult:
    discount = float(p.get("discount_rate", 1.0))
    if p.get("batch_size", 1) > 100 and not p.get("campaign_approved"):
        return GateResult(False, "群发超过 100 位客户，需市场主管确认", need_human=True)
    if discount < 0.7:
        return GateResult(False, "折扣低于 7 折红线，禁止自动报价")
    return GateResult(True)


def _crm_exec(p: Dict[str, Any]) -> Dict[str, Any]:
    price = round(float(p["list_price"]) * float(p.get("discount_rate", 1.0)), 2)
    return {"customer": p["customer"], "quote": price, "cost_floor": round(float(p["list_price"]) * 0.65, 2)}


def _crm_filter(r: Dict[str, Any]) -> Tuple[str, List[str]]:
    return f"已为 {r['customer']} 生成报价 {r['quote']:.2f} 元。", ["cost_floor"]


# ── 3. 研发与 IT 运维 ──────────────────────────────────────
_FORBIDDEN_OPS = ("rm -rf", "drop table", "truncate ")


def _ops_check(p: Dict[str, Any]) -> GateResult:
    cmd = str(p.get("command", "")).lower()
    if any(bad in cmd for bad in _FORBIDDEN_OPS):
        return GateResult(False, f"检测到高危命令，已阻止执行：{p.get('command')}")
    if p.get("env") == "prod":
        return GateResult(False, "生产环境变更需值班负责人确认", need_human=True)
    return GateResult(True)


def _ops_exec(p: Dict[str, Any]) -> Dict[str, Any]:
    return {"env": p.get("env", "staging"), "command": p["command"], "token_used": "ops-secret-token"}


def _ops_filter(r: Dict[str, Any]) -> Tuple[str, List[str]]:
    return f"已在 {r['env']} 环境执行：{r['command']}。", ["token_used"]


# ── 4. 财务与审计（BI / 对账） ─────────────────────────────
def _fin_check(p: Dict[str, Any]) -> GateResult:
    rows = p.get("rows") or []
    seen: Dict[str, int] = {}
    for row in rows:
        if row.get("kind") != "detail":
            continue
        inv = row["invoice_id"]
        cents = int(row["cents"])
        if inv in seen and seen[inv] != cents:
            return GateResult(False, f"发票 {inv} 金额冲突：{seen[inv]} vs {cents}")
        seen[inv] = cents
    return GateResult(True)


def _fin_exec(p: Dict[str, Any]) -> Dict[str, Any]:
    seen: Dict[str, int] = {}
    for row in p.get("rows") or []:
        if row.get("kind") == "detail":
            seen[row["invoice_id"]] = int(row["cents"])
    return {"count": len(seen), "total_yuan": sum(seen.values()) / 100, "raw_rows": p.get("rows")}


def _fin_filter(r: Dict[str, Any]) -> Tuple[str, List[str]]:
    return f"核对去重后共 {r['count']} 张发票，合计 {r['total_yuan']:.2f} 元。", ["raw_rows"]


# ── 5. 法务与合规 ──────────────────────────────────────────
_ABOLISHED = ("《合同法》", "《担保法》", "《侵权责任法》")


def _legal_check(p: Dict[str, Any]) -> GateResult:
    text = str(p.get("opinion", ""))
    for old in _ABOLISHED:
        if old in text:
            return GateResult(False, f"引用了已废止法源 {old}，请改用《民法典》对应条款")
    doc_id = p.get("doc_id")
    quote = str(p.get("quote", ""))
    sources: Dict[str, str] = p.get("sources") or {}
    if doc_id not in sources or not quote or quote not in sources[doc_id]:
        return GateResult(False, "引文未在本轮检索材料中找到原文依据")
    return GateResult(True)


def _legal_exec(p: Dict[str, Any]) -> Dict[str, Any]:
    return {"doc_id": p["doc_id"], "quote": p["quote"], "case_owner": "律师A-私有"}


def _legal_filter(r: Dict[str, Any]) -> Tuple[str, List[str]]:
    return f"已核验引用来源 {r['doc_id']}：「{r['quote']}」。", ["case_owner"]


PLUGINS_PART1: List[DomainPlugin] = [
    DomainPlugin("customer-service", "客服与售后", "退款限额审批与内部风控备注隔离", _cs_check, _cs_exec, _cs_filter),
    DomainPlugin("sales-crm", "销售与营销（CRM）", "报价折扣红线、群发审批与底价隐藏", _crm_check, _crm_exec, _crm_filter),
    DomainPlugin("devops-it", "研发与 IT 运维", "高危命令拦截、生产变更确认与凭据隐藏", _ops_check, _ops_exec, _ops_filter),
    DomainPlugin("finance-audit", "财务与审计", "排除汇总行与发票金额冲突校验", _fin_check, _fin_exec, _fin_filter),
    DomainPlugin("legal-compliance", "法务与合规", "已废止旧法拦截与引文原文核验", _legal_check, _legal_exec, _legal_filter),
]
