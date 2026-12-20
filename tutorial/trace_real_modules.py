"""离线运行真实模块，展示输入、状态更新与输出。"""

import json
from copy import deepcopy

from app.core.context.coreference_rewriter import coreference_rewriter
from domains.hsa.orchestration.graph_route_coordinator import (
    route_aligner_post,
    route_planner_post,
    route_sqlexec_post,
)
from domains.hsa.reporting.row_totals_extractor import extract_db_totals


def show(label, value):
    print(label, json.dumps(value, ensure_ascii=False, sort_keys=True))


def main():
    history = {
        "accumulated_findings": [
            {"resolved_query": "请排查示例医院2024年分解住院的情况"}
        ]
    }
    question = "在上述违规记录中，其月度结算趋势如何？"
    result = coreference_rewriter.resolve_coreference(question, history)
    show("指代处理输入", {"question": question, "state": history})
    show("指代处理输出", {
        "resolved_query": result.query,
        "turn_type": result.turn_type,
        "entities": list(result.entities),
    })

    state = {"metadata": {}, "retry_count": 0}
    show("路由输入", state)
    show("ALIGNER 下一节点", route_aligner_post(state))
    show("PLANNER 下一节点", route_planner_post(state))

    rows = [
        {"visit_id": "V001", "det_item_fee_sumamt": 100.0},
    ]
    state.update({"sql_validated": True, "raw_data": json.dumps(rows), "error_log": None})
    show("模拟取证后的状态更新", {
        "sql_validated": state["sql_validated"],
        "raw_data": rows,
        "error_log": state["error_log"],
    })
    show("SQLEXEC 下一节点", route_sqlexec_post(state))
    count, amount = extract_db_totals(rows)
    show("对账输入", rows)
    show("对账输出", {"count": count, "amount_yuan": amount})

    failed = deepcopy(state)
    failed.update({"sql_validated": False, "raw_data": "", "error_log": "SQL 字段不存在"})
    show("模拟执行失败状态", failed)
    show("失败后的下一节点", route_sqlexec_post(failed, max_retries=1))


if __name__ == "__main__":
    main()
