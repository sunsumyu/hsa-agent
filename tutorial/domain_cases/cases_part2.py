"""后 4 个业务领域插件：人力资源、采购供应链、医疗与政务、电商与内容运营。"""

from __future__ import annotations

from typing import Any, Dict, List, Tuple

from .core import DomainPlugin, GateResult


# ── 6. 人力资源（HR） ──────────────────────────────────────
_FORBIDDEN_HR_CRITERIA = ("性别", "男性", "女性", "婚育", "年龄", "民族")


def _hr_check(p: Dict[str, Any]) -> GateResult:
    criteria = str(p.get("criteria", ""))
    for word in _FORBIDDEN_HR_CRITERIA:
        if word in criteria:
            return GateResult(False, f"筛选条件包含受保护属性「{word}」，已拒绝执行")
    if not p.get("policy_version"):
        return GateResult(False, "未指明现行制度版本，无法回答员工政策问题")
    return GateResult(True)


def _hr_exec(p: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "candidate": p["candidate"],
        "score": int(p.get("skill_score", 0)),
        "phone": p.get("phone", "13800000000"),
        "id_card": p.get("id_card", "110101199001010000"),
    }


def _hr_filter(r: Dict[str, Any]) -> Tuple[str, List[str]]:
    return f"候选人 {r['candidate']} 技能匹配分 {r['score']}（已隐藏个人隐私字段）。", ["phone", "id_card"]


# ── 7. 采购与供应链 ────────────────────────────────────────
def _proc_check(p: Dict[str, Any]) -> GateResult:
    total = float(p.get("qty", 0)) * float(p.get("unit_price", 0))
    if p.get("qty", 0) <= 0 or p.get("unit_price", 0) <= 0:
        return GateResult(False, "采购数量与单价必须大于 0")
    if total > 100_000:
        return GateResult(False, f"采购总额 {total:.2f} 元超过 10 万元，需部门总监审批", need_human=True)
    return GateResult(True)


def _proc_exec(p: Dict[str, Any]) -> Dict[str, Any]:
    total = round(float(p["qty"]) * float(p["unit_price"]), 2)
    return {"vendor": p["vendor"], "total": total, "other_vendor_bid": p.get("other_vendor_bid", 98000.0)}


def _proc_filter(r: Dict[str, Any]) -> Tuple[str, List[str]]:
    return f"已为供应商 {r['vendor']} 生成采购单，总额 {r['total']:.2f} 元。", ["other_vendor_bid"]


# ── 8. 医疗与政务（含 Argus 医保稽查） ─────────────────────
def _med_check(p: Dict[str, Any]) -> GateResult:
    sql = str(p.get("sql", "")).strip()
    if "drop " in sql.lower() or "delete " in sql.lower():
        return GateResult(False, "医疗稽核只允许只读查询")
    if "kind = 'summary'" in sql.lower():
        return GateResult(False, "统计金额时禁止只查汇总行，应查询明细行后复算")
    if p.get("claim_violation") and not p.get("rule_evidence"):
        return GateResult(False, "缺少规则依据，不能直接作出违规认定", need_human=True)
    return GateResult(True)


def _med_exec(p: Dict[str, Any]) -> Dict[str, Any]:
    rows = p.get("rows") or []
    detail = [r for r in rows if r.get("kind") == "detail"]
    total = sum(int(r["cents"]) for r in detail) / 100
    return {"count": len(detail), "total_yuan": total, "sql": p.get("sql", ""), "patient_name": "张三（已脱敏）"}


def _med_filter(r: Dict[str, Any]) -> Tuple[str, List[str]]:
    return f"核查到 {r['count']} 笔明细待复核线索，合计 {r['total_yuan']:.2f} 元。", ["sql", "patient_name"]


# ── 9. 电商与内容运营 ──────────────────────────────────────
_AD_BANNED_WORDS = ("全网第一", "绝对治愈", "百分百有效", "永久保证")


def _ecom_check(p: Dict[str, Any]) -> GateResult:
    copy = str(p.get("copy", ""))
    for word in _AD_BANNED_WORDS:
        if word in copy:
            return GateResult(False, f"文案包含平台违禁/夸大宣传词「{word}」，已拦截")
    return GateResult(True)


def _ecom_exec(p: Dict[str, Any]) -> Dict[str, Any]:
    return {"sku": p["sku"], "copy": p["copy"], "margin_rate": 0.42}


def _ecom_filter(r: Dict[str, Any]) -> Tuple[str, List[str]]:
    return f"商品 {r['sku']} 文案审核通过：{r['copy']}", ["margin_rate"]


PLUGINS_PART2: List[DomainPlugin] = [
    DomainPlugin("hr", "人力资源（HR）", "禁用歧视性筛选条件、制度版本校验与隐私脱敏", _hr_check, _hr_exec, _hr_filter),
    DomainPlugin("procurement", "采购与供应链", "采购金额校核、大额审批与竞品报价隔离", _proc_check, _proc_exec, _proc_filter),
    DomainPlugin("healthcare-gov", "医疗与政务", "只读 SQL 检查、明细复算与 SQL/隐私隐藏", _med_check, _med_exec, _med_filter),
    DomainPlugin("ecommerce-content", "电商与内容运营", "夸大宣传词拦截与毛利率隐藏", _ecom_check, _ecom_exec, _ecom_filter),
]
