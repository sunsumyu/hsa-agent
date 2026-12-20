"""
源码精读第 8 章配套实验：确定性对账（剥离 UNION ALL 汇总尾行）与五章节报告骨架
=================================================================================
对应真实源码：
- domains/hsa/reporting/row_totals_extractor.py
- domains/hsa/reporting/report_renderer.py
运行方式：python tutorial/code/ch08_deterministic_reconciliation.py（只使用标准库，不调用模型）
"""

from __future__ import annotations
from typing import Any, Dict, List, Tuple

SUMMARY_MARKERS = ("全局汇总", "全库总计", "汇总", "总计", "合计")


def is_summary_row(row: Dict[str, Any]) -> bool:
    """识别 UNION ALL / ROLLUP 拼接出来的汇总尾行，防止与明细行重复累加。"""
    for val in row.values():
        if isinstance(val, str) and any(marker in val for marker in SUMMARY_MARKERS):
            return True
    return False


def reconcile_rows(db_rows: List[Dict[str, Any]], amount_col: str = "det_item_fee_sumamt") -> Tuple[int, float]:
    """确定性对账核心：剥离汇总尾行，严格不把药品数量 `cnt` 当作记录笔数。"""
    detail_rows = [r for r in db_rows if not is_summary_row(r)]
    finding_count = len(detail_rows)
    total_amount = round(sum(float(r.get(amount_col) or 0.0) for r in detail_rows), 2)
    return finding_count, total_amount


def evaluate_risk_level(finding_count: int, total_amount: float) -> str:
    """确定性风险评级（对应 report_renderer.DEFAULT_RISK_THRESHOLDS）。"""
    if total_amount >= 50_000 or finding_count >= 10:
        return "高"
    if total_amount >= 10_000 or finding_count >= 3:
        return "中"
    return "低"


def demo() -> None:
    # 模拟 ClickHouse 返回：3 条合成明细 + 1 条 UNION ALL 汇总尾行（注意 cnt=药品盒数，不是记录笔数！）
    raw_rows = [
        {"city_name": "六盘水市", "psn_name": "P001", "hilist_name": "益母草颗粒", "cnt": 1.0, "det_item_fee_sumamt": 14.0},
        {"city_name": "六盘水市", "psn_name": "P002", "hilist_name": "益母草颗粒", "cnt": 1.0, "det_item_fee_sumamt": 7.0},
        {"city_name": "六盘水市", "psn_name": "P003", "hilist_name": "益母草颗粒", "cnt": 2.0, "det_item_fee_sumamt": 11.2},
        {"city_name": "全局汇总", "psn_name": "-", "hilist_name": "-", "cnt": 4.0, "det_item_fee_sumamt": 32.2},
    ]

    naive_sum = round(sum(r["det_item_fee_sumamt"] for r in raw_rows), 2)
    count, exact_sum = reconcile_rows(raw_rows)
    risk = evaluate_risk_level(count, exact_sum)

    print(f"未剥离汇总尾行的累加结果: {naive_sum} 元")
    print(f"确定性对账结果: 违规笔数 = {count} 笔, 总涉案金额 = {exact_sum} 元, 风险等级 = {risk}")

    assert naive_sum == 64.4
    assert count == 3 and exact_sum == 32.2 and risk == "中"

    # 零发现基线验证
    zero_count, zero_sum = reconcile_rows([])
    print(f"零发现基线: 违规笔数 = {zero_count}, 总涉案金额 = {zero_sum}（确认查询成功且范围正确时，表示本范围内没有发现）")
    assert zero_count == 0 and zero_sum == 0.0

    print("\n第 8 章确定性对账与零发现基线实验全部通过。")


if __name__ == "__main__":
    demo()
