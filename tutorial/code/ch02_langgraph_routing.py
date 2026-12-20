"""
源码精读第 2 章配套实验：固定流程主干与条件路由
================================================================
对应真实源码：domains/hsa/orchestration/graph_route_coordinator.py
运行方式：python tutorial/code/ch02_langgraph_routing.py（只使用标准库，不调用模型）
"""

from __future__ import annotations
from dataclasses import dataclass, field
from typing import List, Optional

MAX_RETRIES = 1
MAX_TOOL_STEPS = 5


@dataclass
class MiniAuditState:
    user_question: str
    sql_validated: bool = False
    raw_data: str = ""
    error_log: Optional[str] = None
    retry_count: int = 0
    plan_retry_count: int = 0
    sql_retry_count: int = 0
    tool_step_count: int = 0
    synthesis_done: bool = False
    trace: List[str] = field(default_factory=list)


def route_sqlexec_post(state: MiniAuditState) -> str:
    """精简版 SQLEXEC 条件路由器，复现 Argus-Agent 的判断顺序与重试上限。"""
    if state.synthesis_done:
        return "CONSOLIDATOR"

    # 1. 发生校验或执行错误，且未达重试上限 -> 交给 CRITIC 判断错误
    if state.error_log and state.retry_count < MAX_RETRIES:
        return "CRITIC"

    # 2. 已取得有效查询结果 -> 直接进入 CONSOLIDATOR，不再让模型复述一轮
    if state.sql_validated and state.raw_data and not state.error_log:
        return "CONSOLIDATOR"

    # 3. 超过工具步数上限 -> 结束工具循环
    if state.tool_step_count >= MAX_TOOL_STEPS:
        return "CONSOLIDATOR"

    return "CONSOLIDATOR"


def route_critic_post(state: MiniAuditState) -> str:
    """精简版 CRITIC 条件路由器：区分“方法论/意图错”与“SQL/执行错”。"""
    err = state.error_log or ""
    is_intent_error = any(k in err for k in ("方法论", "意图", "Gate 1"))

    if is_intent_error:
        if state.plan_retry_count > MAX_RETRIES or state.retry_count > MAX_RETRIES:
            return "CONSOLIDATOR"  # 达到重试上限，结束自动纠错
        return "PLANNER"

    if state.sql_retry_count > MAX_RETRIES or state.retry_count > MAX_RETRIES:
        return "CONSOLIDATOR"      # 达到重试上限，结束自动纠错
    return "SQLEXEC"


def demo() -> None:
    # 场景 1：已取得有效查询结果，直接进入 CONSOLIDATOR
    s1 = MiniAuditState(
        user_question="查六盘水市男性患者开具益母草颗粒明细",
        sql_validated=True,
        raw_data="[{'psn_name': 'P001', 'det_item_fee_sumamt': 14.0}]",
    )
    next_1 = route_sqlexec_post(s1)
    print(f"[场景 1 取证完成] SQLEXEC -> {next_1}")
    assert next_1 == "CONSOLIDATOR"

    # 场景 2：SQL 首次报错（retry_count=0 < MAX_RETRIES=1）-> 去 CRITIC -> 返回 SQLEXEC
    s2 = MiniAuditState(
        user_question="查分解住院",
        error_log="ClickHouse 字段不存在: gender",
        retry_count=0,
        sql_retry_count=0,
    )
    next_2a = route_sqlexec_post(s2)
    s2.retry_count += 1
    s2.sql_retry_count += 1
    next_2b = route_critic_post(s2)
    print(f"[场景 2 首次 SQL 报错] SQLEXEC -> {next_2a} -> {next_2b}")
    assert next_2a == "CRITIC" and next_2b == "SQLEXEC"

    # 场景 3：二次依然报错（retry_count=1 已达 MAX_RETRIES=1）-> 结束自动纠错，进入 CONSOLIDATOR
    next_3 = route_sqlexec_post(s2)
    print(f"[场景 3 达到重试上限] SQLEXEC (retry={s2.retry_count}) -> {next_3}")
    assert next_3 == "CONSOLIDATOR"

    # 场景 4：Gate 1 意图错 -> CRITIC 返回 PLANNER（不误返回 SQLEXEC）
    s4 = MiniAuditState(
        user_question="查各医院排名",
        error_log="Gate 1 意图校验失败：方法论遗漏分组维度",
        retry_count=1,
        plan_retry_count=1,
    )
    next_4 = route_critic_post(s4)
    print(f"[场景 4 意图错误返回规划] CRITIC -> {next_4}")
    assert next_4 == "PLANNER"

    print("\n第 2 章状态机与路由实验全部通过。")


if __name__ == "__main__":
    demo()
