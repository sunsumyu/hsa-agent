"""Unit tests for negation-window handling in HSA TierClassifier."""

import pytest

from domains.hsa.multi_agent.contracts import ExecutionTier
from domains.hsa.multi_agent.tier_classifier import classify_execution_plan


@pytest.mark.unit
@pytest.mark.parametrize(
    "query",
    [
        "这次不用看图谱，只统计全院门诊总费用",
        "不考虑临床豁免，直接汇总超标金额",
        "别走全面体检，只查单笔大额记录",
        "排除团伙关联分析，统计本月住院人次",
    ],
)
def test_negated_l2_keywords_do_not_trigger_multi_agent(query):
    plan = classify_execution_plan(query)
    assert plan.tier == ExecutionTier.L1_SOLO_SQL


@pytest.mark.unit
def test_unnegated_l2_keywords_still_trigger_multi_agent():
    graph_plan = classify_execution_plan("排查共用手机的团伙欺诈环")
    assert graph_plan.tier == ExecutionTier.L2_MULTI_AGENT
    assert graph_plan.requires_graph is True

    sweep_plan = classify_execution_plan("对某医院开展全面体检，不用看图谱")
    assert sweep_plan.tier == ExecutionTier.L2_MULTI_AGENT
    assert sweep_plan.requires_graph is False
