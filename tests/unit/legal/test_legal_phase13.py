"""
tests/unit/legal/test_legal_phase13.py
======================================
Phase 13 深度集成验证测试：
1. build_procedural_and_guarantee_advisory 自动从自然语言抽取管辖与担保门禁结论
2. reporter_node 即使在 Judge LLM 遗漏程序/担保段落时仍确定性注入，并产出 quality_score 与 procedural_advisory
3. _build_legal_node_payload 向 SSE 流透传 quality_score 与 procedural_advisory，且工作台 HTML 完整渲染
4. 72 题 19 维度法律对抗基准 100% 通过
"""

from __future__ import annotations

import pytest
from starlette.testclient import TestClient

from domains.legal.api.routes.legal_chat import _build_legal_node_payload
from app.main import app
from domains.legal.agents.fact_extractor import extract_case_metrics
from domains.legal.eval.legal_benchmark import LegalBenchmarkRunner
from domains.legal.gates import build_procedural_and_guarantee_advisory
from domains.legal.graph import reporter_node
from domains.legal.registry.law_grounding import build_statute_registry_citations


def test_procedural_advisory_branches():
    txt_con = "工程款200万元约定由原告住所地法院管辖，第三人愿提供担保。"
    md1, d1 = build_procedural_and_guarantee_advisory(
        "建设工程施工合同纠纷", txt_con, extract_case_metrics(txt_con)
    )
    assert "CHOICE_OF_COURT_OVERRIDDEN_BY_EXCLUSIVE" in d1["jurisdiction"]["risk_flags"]
    assert "DEFAULT_GENERAL_GUARANTEE_PRESUMPTION" in d1["guarantee"]["risk_flags"]
    assert "【程序管辖与主管核验】" in md1 and "【保证责任与担保决议核验】" in md1

    txt_arb = "约定提交北京仲裁委员会仲裁，并由甲公司作为保证人为控股股东提供关联担保，未提供股东会决议。"
    md2, d2 = build_procedural_and_guarantee_advisory(
        "民间借贷纠纷", txt_arb, extract_case_metrics(txt_arb)
    )
    assert d2["jurisdiction"]["arbitration_valid"] is True
    assert "ARBITRATION_EXCLUDES_COURT" in d2["jurisdiction"]["risk_flags"]
    assert "MISSING_SHAREHOLDER_RESOLUTION_RELATED_GUARANTEE" in d2["guarantee"]["risk_flags"]
    assert "北京仲裁委员会" in md2

    txt_exp = "一般保证，直至本息还清为止。借款2024年1月15日到期后仅催告保证人，2024年8月20日起诉保证人。"
    md3, d3 = build_procedural_and_guarantee_advisory(
        "民间借贷纠纷", txt_exp, extract_case_metrics(txt_exp)
    )
    assert d3["guarantee"]["guarantee_expired"] is True
    assert "GENERAL_GUARANTEE_REQUIRES_LAWSUIT_NOT_DEMAND" in d3["guarantee"]["risk_flags"]

    txt_clean = "买方尚欠货款12万元未付。"
    md4, d4 = build_procedural_and_guarantee_advisory(
        "买卖合同纠纷", txt_clean, extract_case_metrics(txt_clean)
    )
    assert d4["guarantee"] is None
    assert d4["jurisdiction"]["risk_flags"] == []


@pytest.mark.asyncio
async def test_reporter_node_injects_advisory_and_quality_score(monkeypatch):
    async def _stub_adjudicate(self, *args, **kwargs):
        return "【法官初步评判】原告请求被告返还借款本金20万元。", {"prompt": 10, "completion": 20, "model_id": "stub"}

    monkeypatch.setattr("domains.legal.agents.judge_adjudicator.JudgeAdjudicator.aadjudicate", _stub_adjudicate)
    ledger = build_statute_registry_citations("民间借贷纠纷")
    state = {
        "thread_id": "t-p13",
        "metadata": {
            "cause": "民间借贷纠纷",
            "user_question": "约定提交北京仲裁委员会仲裁，借款20万元，并由甲公司为股东提供关联担保且未召开股东会。",
        },
        "structured_metrics": {"principal_cny": 200000.0},
        "citation_ledger": ledger,
        "evidence_items": [],
        "dialectic_history": [],
    }
    out = await reporter_node(state)
    disp = out["final_disposition"]
    assert "【程序管辖与主管核验】" in disp
    assert "【保证责任与担保决议核验】" in disp
    assert out["metadata"]["quality_score"]["overall_score"] > 0
    assert out["metadata"]["procedural_advisory"]["jurisdiction"]["arbitration_institution"] == "北京仲裁委员会"

    payload, _ = _build_legal_node_payload("REPORTER", out, [])
    assert payload["quality_score"]["overall_score"] == out["metadata"]["quality_score"]["overall_score"]
    assert payload["procedural_advisory"]["guarantee"]["corporate_guarantee_valid"] is False


def test_workbench_renders_sse_telemetry_and_benchmark_72_passes():
    with TestClient(app) as client:
        wb_html = client.get("/legal/workbench").text
    assert "quality_score" in wb_html
    assert "procedural_advisory" in wb_html

    report = LegalBenchmarkRunner().run_all()
    assert report.total_cases >= 72
    assert report.passed_cases == report.total_cases, [r for r in report.results if not r.passed]
    assert len(report.dimensions) >= 19
    assert report.overall_pass_rate == 1.0
