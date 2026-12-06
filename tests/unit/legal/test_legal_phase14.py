"""
tests/unit/legal/test_legal_phase14.py
======================================
Phase 14 法律智能体升级验证测试：
1. 强制执行申请书 (enforcement_application) 与财产保全申请书 (preservation_application) .docx 生成及 API 导出
2. analyze_contract_redlines 与 ContractReviewer 自动检出“或裁或诉”及公司关联担保缺失决议高危红线
3. LegalStreamCoordinator 双域流式入口写入 SHA-256 防篡改审计链 (ETHICAL_WALL / COORDINATOR_STREAM)
4. 工作台 HTML 与 78 题 20 维度对抗基准 100% 通过
"""

from __future__ import annotations

import pytest
from starlette.testclient import TestClient

from domains.legal.api.legal_stream_coordinator import LegalStreamCoordinator
from app.main import app
from domains.legal.agents.contract_reviewer import contract_reviewer
from domains.legal.documents import (
    PartyInfo,
    PleadingRequest,
    analyze_contract_redlines,
    build_pleading_docx,
    extract_text_from_bytes,
)
from domains.legal.eval.legal_benchmark import LegalBenchmarkRunner
from domains.legal.security.audit_trail import LegalAuditTrail
from domains.legal.security.case_isolation import LegalEthicalWallError


def test_enforcement_and_preservation_docx_generation():
    enf_bytes, enf_meta = build_pleading_docx(
        PleadingRequest(
            doc_type="enforcement_application",
            cause_of_action="民间借贷纠纷",
            plaintiff=PartyInfo(name="上海星河科技有限公司"),
            defendant=PartyInfo(name="杭州云帆贸易有限公司"),
            claim_amount=100000.0,
            due_date="2024-01-01",
            draft_date="2024-04-10",
        )
    )
    assert enf_meta["doc_type"] == "enforcement_application"
    enf_txt, _ = extract_text_from_bytes("enforcement.docx", enf_bytes)
    assert "民 事 强 制 执 行 申 请 书" in enf_txt
    assert "1750.0" in enf_txt
    assert "第二百四十六条" in enf_txt

    pres_bytes, pres_meta = build_pleading_docx(
        PleadingRequest(
            doc_type="preservation_application",
            cause_of_action="买卖合同纠纷",
            plaintiff=PartyInfo(name="南京远景公司"),
            defendant=PartyInfo(name="苏州制造公司"),
            claim_amount=200000.0,
        )
    )
    assert pres_meta["preservation_fee"] == 1520.0
    pres_txt, _ = extract_text_from_bytes("preservation.docx", pres_bytes)
    assert "诉 讼 财 产 保 全 申 请 书" in pres_txt
    assert "1520.0" in pres_txt
    assert "第一百零三条" in pres_txt


def test_redline_and_reviewer_catch_arbitration_and_corporate_guarantee():
    arb_edits = analyze_contract_redlines("争议可提交上海仲裁委员会仲裁，也可向法院起诉。")
    assert any(e.clause_ref == "争议解决与仲裁效力红线" and e.risk_level == "高危" for e in arb_edits)

    gua_edits = analyze_contract_redlines("由丙公司为控股股东提供担保，直至主债务本息还清为止。")
    assert any(e.clause_ref == "担保方式、保证期间与公司决议条款" and "公司法" in e.statute_basis for e in gua_edits)

    appendix = contract_reviewer._deterministic_redline_appendix("争议可申请北京仲裁委员会仲裁，也可以向人民法院起诉。")
    assert "或裁或诉" in appendix

    clean_edits = analyze_contract_redlines(
        "借款合同：2024年11月1日签订，年利率10%。双方确认交付验收异议期7日，争议由守约方所在地法院管辖，首部地址为有效送达地址。"
    )
    assert not any(e.risk_level == "高危" for e in clean_edits)


@pytest.mark.asyncio
async def test_coordinator_records_ethical_wall_and_stream_to_audit_trail(tmp_path, monkeypatch):
    import domains.legal.security.audit_trail as trail_mod
    import domains.legal.security.case_isolation as iso_mod

    temp_trail = LegalAuditTrail(db_path=str(tmp_path / "coord_p14.db"))
    monkeypatch.setattr(trail_mod, "legal_audit_trail", temp_trail)
    monkeypatch.setattr(iso_mod, "verify_case_access", lambda *a, **k: (_ for _ in ()).throw(LegalEthicalWallError("伦理墙隔离")))

    coord = LegalStreamCoordinator()
    chunks = []
    async for pkt in coord.coordinate_legal_stream(
        session_id="p14-sess-1", message="test", tenant_id="firm-p14", user_id="u-bad"
    ):
        chunks.append(pkt)
    assert "伦理墙隔离" in "".join(chunks)

    monkeypatch.setattr(iso_mod, "verify_case_access", lambda *a, **k: None)

    async def _stub_mode(*args, **kwargs):
        yield "ok"

    monkeypatch.setattr("domains.legal.api.legal_stream_coordinator._stream_direct_legal_mode", _stub_mode)
    ok_chunks = []
    async for pkt in coord.coordinate_legal_stream(
        session_id="p14-sess-2", message="【模式：合同审查】借款10万", tenant_id="firm-p14", user_id="u-ok"
    ):
        ok_chunks.append(pkt)
    assert "ok" in ok_chunks

    ver = temp_trail.verify_chain()
    assert ver.valid is True
    assert temp_trail.query(tenant_id="firm-p14", user_id="u-bad", limit=5)[0].action == "ETHICAL_WALL"
    assert temp_trail.query(tenant_id="firm-p14", user_id="u-ok", limit=5)[0].action == "COORDINATOR_STREAM"


def test_phase14_endpoint_workbench_and_78_benchmark():
    with TestClient(app) as client:
        resp = client.post(
            "/legal/export-pleading",
            json={
                "doc_type": "enforcement_application",
                "cause_of_action": "民间借贷纠纷",
                "claim_amount": 100000,
                "due_date": "2024-01-01",
                "draft_date": "2024-04-10",
            },
        )
        assert resp.status_code == 200
        assert resp.headers["x-legal-doc-type"] == "enforcement_application"

        wb_html = client.get("/legal/workbench").text
    assert "enforcement_application" in wb_html
    assert "preservation_application" in wb_html

    report = LegalBenchmarkRunner().run_all()
    assert report.total_cases == 78
    assert report.passed_cases == 78, [r for r in report.results if not r.passed]
    assert len(report.dimensions) == 20
    assert report.overall_pass_rate == 1.0
