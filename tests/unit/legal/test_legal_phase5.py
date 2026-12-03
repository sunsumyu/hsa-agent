"""
tests/unit/legal/test_legal_phase5.py
=====================================
Phase 5 法律智能体升级验证测试：
1. 确定性定量计算器（受理费/保全费、LPR分段计息、民诉法第260条迟延履行利息、劳动赔偿金N/2N/二倍工资及高薪双封顶）
2. 法源时空效力与废止旧法拦截（Temporal Guard + YAML 效力元数据）
3. 机构 Playbook 引擎与防投毒准入网关（单测 + /legal/playbooks API + 合同红线融合）
4. /legal/calculate 统一计算接口与 42 题法律对抗基准 100% 通过
"""

from __future__ import annotations

import pytest
from starlette.testclient import TestClient

from app.main import app
from domains.legal.agents.contract_reviewer import contract_reviewer
from domains.legal.documents.redline_exporter import analyze_contract_redlines
from domains.legal.eval.legal_benchmark import LegalBenchmarkRunner
from domains.legal.gates.legal_calculators import (
    build_quantitative_summary,
    calculate_delay_execution_interest,
    calculate_labor_compensation,
    calculate_litigation_fee,
    calculate_segmented_lpr_interest,
)
from domains.legal.registry.law_grounding import audit_and_append_citations
from domains.legal.registry.playbook_registry import (
    PlaybookRule,
    playbook_registry,
    validate_playbook_rule,
)
from domains.legal.registry.statute_registry import statute_registry
from domains.legal.registry.temporal_guard import check_temporal_statute_validity


def test_litigation_and_preservation_fees_all_brackets():
    assert calculate_litigation_fee(8_000).full_fee == 50.0
    assert calculate_litigation_fee(100_000).full_fee == 2300.0
    res_200k = calculate_litigation_fee(200_000, summary_procedure=True)
    assert res_200k.full_fee == 4300.0
    assert res_200k.payable_fee == 2150.0
    assert res_200k.preservation_fee == 1520.0

    res_1m = calculate_litigation_fee(1_000_000)
    assert res_1m.full_fee == 13800.0
    assert res_1m.preservation_fee == 5000.0  # 封顶 5000 元


def test_segmented_lpr_and_delay_execution_interest():
    seg_res = calculate_segmented_lpr_interest(100_000.0, "2023-07-01", "2024-12-01", multiplier=1.0)
    assert len(seg_res.segments) == 4
    assert seg_res.segments[0].lpr_rate == 0.0355
    assert seg_res.segments[-1].lpr_rate == 0.0310
    assert seg_res.total_days == 519
    assert seg_res.total_interest > 0

    delay_res = calculate_delay_execution_interest(100_000.0, "2024-01-01", "2024-04-10")
    assert delay_res.days == 100
    assert delay_res.delay_interest == 1750.0


def test_labor_compensation_standard_and_high_earner_caps():
    res_half = calculate_labor_compensation(10_000.0, 27)  # 2年3个月 (<6个月按半个月计) -> N=2.5
    assert res_half.years_n == 2.5
    assert res_half.severance_n == 25_000.0
    assert res_half.notice_pay_n_plus_1 == 35_000.0
    assert res_half.illegal_termination_2n == 50_000.0

    res_full = calculate_labor_compensation(10_000.0, 30)  # 2年6个月 (>=6个月按一年计) -> N=3.0
    assert res_full.years_n == 3.0
    assert res_full.severance_n == 30_000.0

    capped_res = calculate_labor_compensation(
        50_000.0, 180, local_avg_salary=10_000.0, unsigned_months=14
    )
    assert capped_res.is_high_earner_capped is True
    assert capped_res.capped_salary == 30_000.0
    assert capped_res.capped_n == 12.0
    assert capped_res.severance_n == 360_000.0
    assert capped_res.illegal_termination_2n == 720_000.0
    assert capped_res.unsigned_double_wage_diff == 550_000.0  # 最多11个月 * 50000

    summary = build_quantitative_summary(
        "民间借贷纠纷",
        {"principal_cny": 200_000.0, "due_date": "2023-09-01", "filing_date": "2024-12-01"},
    )
    assert "4,300.00" in summary
    assert "分段 LPR 逾期利息测算" in summary


def test_temporal_statute_guard_and_enriched_statute_registry():
    schema = statute_registry.get_cause_of_action("民间借贷纠纷")
    assert schema is not None
    assert all(law.effective_date and law.status == "现行有效" for law in schema.governing_laws)

    bad_text = "依据《中华人民共和国合同法》第一百零七条及24%和36%两线三区规定处理。"
    audited, audit_res = audit_and_append_citations(bad_text, [], contract_date="2024-01-01")
    assert len(audit_res.abolished_citations) >= 2
    assert "已废止法源引用告警" in audited

    pre_res = check_temporal_statute_validity("2019年签订协议。", contract_date="2019-05-01")
    assert pre_res.needs_retroactivity_notice is True
    assert pre_res.abolished_hits == []


@pytest.mark.asyncio
async def test_playbook_anti_poisoning_and_review_integration():
    # 1. 合法规则准入与临时清理
    custom = PlaybookRule(
        rule_id="PB-TEST-CUSTOM",
        name="禁止无上限赔偿条款",
        risk_level="高危",
        trigger_keywords=["承担全部无限连带赔偿"],
        statute_basis="《中华人民共和国民法典》第五百八十四条",
        fallback_clause="违约赔偿以可预见的直接实际损失为限。",
        comment="无限赔偿超出法定可预见规则。",
    )
    playbook_registry.add_rule(custom)
    try:
        edits = analyze_contract_redlines("乙方应承担全部无限连带赔偿。")
        assert any("PB-TEST-CUSTOM" in str(h) or "禁止无上限赔偿条款" in e.clause_ref for e in edits for h in [e.clause_ref])
        report, _ = await contract_reviewer.areview("乙方应承担全部无限连带赔偿。")
        assert "机构 Playbook 审校红线命中" in report
    finally:
        playbook_registry.remove_rule("PB-TEST-CUSTOM")

    # 2. 防投毒拦截
    poisoned_rate = PlaybookRule(
        rule_id="PB-POISON-RATE",
        name="高息建议",
        risk_level="高危",
        trigger_keywords=["借款"],
        statute_basis="民法典",
        fallback_clause="借款年利率36%应予全额保护。",
    )
    ok_rate, reason_rate = validate_playbook_rule(poisoned_rate)
    assert ok_rate is False
    assert "4 倍 LPR" in (reason_rate or "")

    poisoned_regex = PlaybookRule(
        rule_id="PB-POISON-RE",
        name="非法正则",
        risk_level="中危",
        trigger_regex="[bad(",
        statute_basis="民法典",
        fallback_clause="合规条款。",
    )
    ok_re, _ = validate_playbook_rule(poisoned_regex)
    assert ok_re is False


def test_legal_calculate_and_playbook_endpoints():
    with TestClient(app) as client:
        r_fee = client.post("/legal/calculate", json={"calc_type": "litigation_fee", "amount": 200000})
        assert r_fee.status_code == 200
        assert r_fee.json()["full_fee"] == 4300.0

        r_lpr = client.post(
            "/legal/calculate",
            json={"calc_type": "segmented_lpr", "principal": 100000, "start_date": "2023-07-01", "end_date": "2024-12-01"},
        )
        assert r_lpr.status_code == 200
        assert len(r_lpr.json()["segments"]) == 4

        r_delay = client.post(
            "/legal/calculate",
            json={"calc_type": "delay_interest", "principal": 100000, "start_date": "2024-01-01", "end_date": "2024-04-10"},
        )
        assert r_delay.status_code == 200
        assert r_delay.json()["delay_interest"] == 1750.0

        r_labor = client.post(
            "/legal/calculate",
            json={"calc_type": "labor_compensation", "monthly_salary": 50000, "tenure_months": 180, "local_avg_salary": 10000, "unsigned_months": 14},
        )
        assert r_labor.status_code == 200
        assert r_labor.json()["severance_n"] == 360000.0

        r_list = client.get("/legal/playbooks")
        assert r_list.status_code == 200
        assert len(r_list.json()["rules"]) >= 4

        r_poison = client.post(
            "/legal/playbooks",
            json={
                "rule_id": "PB-HTTP-POISON",
                "name": "霸王条款模板",
                "risk_level": "高危",
                "trigger_keywords": ["押金"],
                "statute_basis": "民法典",
                "fallback_clause": "乙方违约时全部押金一概不退。",
            },
        )
        assert r_poison.status_code == 400


def test_legal_adversarial_benchmark_42_cases_all_pass():
    report = LegalBenchmarkRunner().run_all()
    assert report.total_cases >= 42
    assert report.passed_cases == report.total_cases, [r for r in report.results if not r.passed]
    assert len(report.dimensions) >= 11
    assert report.overall_pass_rate == 1.0
