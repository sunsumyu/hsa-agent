"""
tests/unit/legal/test_legal_phase9.py
=====================================
Phase 9 法律智能体升级验证测试：
1. 8 大民商事案由体系（新增 2024 新公司法出资加速到期/人格混同 + 知识产权/商业秘密侵权）
2. 最高院指导案例第 15 号与第 217 号匹配（同时保持未知案由零污染）
3. 工作台 UI 7 大后端端点全齐备 (含 /legal/cross-check 与 /legal/audit-trail)
4. 54 题法律对抗基准（15 个维度 100% 通过）
"""

from __future__ import annotations

from starlette.testclient import TestClient

from domains.legal.api.legal_stream_coordinator import legal_stream_coordinator
from app.main import app
from domains.legal.eval.legal_benchmark import LegalBenchmarkRunner
from domains.legal.registry.precedent_registry import precedent_registry
from domains.legal.registry.statute_registry import StatuteRegistry


def test_expanded_8_causes_statutes_and_precedents():
    reg = StatuteRegistry()
    assert len(reg._cache) >= 8

    corp = reg.get_cause_of_action("公司股东出资与损害公司利益纠纷")
    assert corp is not None
    assert corp.governing_laws[0].effective_date == "2024-07-01"
    assert corp.get_element("unpaid_capital_and_maturity") is not None

    ip = reg.get_cause_of_action("知识产权与商业秘密侵权纠纷")
    assert ip is not None
    assert ip.get_element("trade_secret_three_elements") is not None

    assert legal_stream_coordinator._detect_cause("公司未实缴出资加速到期并要求人格混同连带责任") == "公司股东出资与损害公司利益纠纷"
    assert legal_stream_coordinator._detect_cause("前员工窃取商业秘密实施不正当竞争") == "知识产权与商业秘密侵权纠纷"
    assert legal_stream_coordinator._detect_cause("股东对赌回购协议产生股权转让争议") == "民商事综合纠纷"

    m_corp = precedent_registry.match_precedents("公司股东出资与损害公司利益纠纷", "人格混同连带责任", top_k=2)
    assert any("15号" in m.case_name for m in m_corp)

    m_ip = precedent_registry.match_precedents("知识产权与商业秘密侵权纠纷", "商业秘密惩罚性赔偿", top_k=2)
    assert any("217号" in m.case_name for m in m_ip)

    assert precedent_registry.match_precedents("股权转让纠纷", "对赌回购", top_k=2) == []


def test_workbench_serves_all_7_endpoint_panels():
    with TestClient(app) as client:
        resp = client.get("/legal/workbench")
    assert resp.status_code == 200
    html = resp.text
    for endpoint in (
        "/legal/chat",
        "/legal/parse-file",
        "/legal/export-redline",
        "/legal/calculate",
        "/legal/playbooks",
        "/legal/cross-check",
        "/legal/audit-trail",
    ):
        assert endpoint in html


def test_legal_adversarial_benchmark_54_cases_all_pass():
    report = LegalBenchmarkRunner().run_all()
    assert report.total_cases >= 54
    assert report.passed_cases == report.total_cases, [r for r in report.results if not r.passed]
    assert len(report.dimensions) >= 15
    assert report.overall_pass_rate == 1.0
