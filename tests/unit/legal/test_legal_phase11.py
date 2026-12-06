"""
tests/unit/legal/test_legal_phase11.py
======================================
Phase 11 法律智能体升级验证测试：
1. JurisdictionEvaluator（有效仲裁排斥、或裁或诉无效、仲裁机构不明、不动产专属管辖覆盖、劳动仲裁前置、跨省中院/高院级别门槛、民间借贷法定管辖地）
2. audit_uploaded_files + TimelineEvent（真实 .docx + .txt 批量二进制上传质证、按日期升序时间轴与日期倒挂告警）
3. POST /legal/jurisdiction-check 与 POST /legal/cross-check-files API 契约及 SHA-256 审计记录
4. 工作台 UI 与 README 齐备全 10 个核心端点 + 62 题 17 维对抗基准 100% 通过
"""

from __future__ import annotations

import os

from starlette.testclient import TestClient

from app.main import app
from domains.legal.documents import PleadingRequest, audit_uploaded_files, build_pleading_docx
from domains.legal.eval.legal_benchmark import LegalBenchmarkRunner
from domains.legal.gates import JurisdictionEvaluator


def test_jurisdiction_evaluator_rules():
    ev = JurisdictionEvaluator()

    arb_ok = ev.evaluate(
        cause_of_action="民间借贷纠纷",
        clause_text="因本合同引起的争议，双方约定提交上海仲裁委员会仲裁。",
    )
    assert arb_ok.forum == "arbitration"
    assert arb_ok.arbitration_valid is True
    assert arb_ok.arbitration_institution == "上海仲裁委员会"
    assert "ARBITRATION_EXCLUDES_COURT" in arb_ok.risk_flags

    either_or = ev.evaluate(
        cause_of_action="买卖合同纠纷",
        clause_text="双方可提交北京仲裁委员会仲裁，也可以向原告住所地人民法院起诉。",
    )
    assert either_or.forum == "court"
    assert either_or.arbitration_valid is False
    assert "INVALID_EITHER_ARBITRATION_OR_LITIGATION" in either_or.risk_flags

    ambig = ev.evaluate(
        cause_of_action="买卖合同纠纷",
        clause_text="争议交由当地仲裁委员会仲裁。",
    )
    assert ambig.forum == "court"
    assert ambig.arbitration_valid is False
    assert "AMBIGUOUS_ARBITRATION_INSTITUTION" in ambig.risk_flags

    exclusive = ev.evaluate(
        cause_of_action="房屋租赁合同纠纷",
        clause_text="双方协议约定由原告住所地人民法院管辖。",
    )
    assert exclusive.exclusive_jurisdiction is True
    assert "CHOICE_OF_COURT_OVERRIDDEN_BY_EXCLUSIVE" in exclusive.risk_flags

    labor = ev.evaluate(cause_of_action="劳动争议纠纷")
    assert "MANDATORY_LABOR_ARBITRATION_PREREQUISITE" in labor.risk_flags

    inter_court = ev.evaluate(
        cause_of_action="买卖合同纠纷",
        claim_amount=150_000_000,
        cross_province=True,
    )
    assert inter_court.court_level == "中级人民法院"
    assert "INTERMEDIATE_COURT_THRESHOLD_TRIGGERED" in inter_court.risk_flags

    high_court = ev.evaluate(cause_of_action="民间借贷纠纷", claim_amount=5_500_000_000)
    assert high_court.court_level == "高级人民法院"
    assert "HIGH_COURT_THRESHOLD_TRIGGERED" in high_court.risk_flags

    lending = ev.evaluate(cause_of_action="民间借贷纠纷")
    assert "接收货币一方所在地" in lending.recommended_venue


def test_audit_uploaded_files_with_real_docx_and_timeline():
    docx_bytes, _ = build_pleading_docx(
        PleadingRequest(
            doc_type="complaint",
            cause_of_action="民间借贷纠纷",
            facts_and_reasons="借条：出借人上海星河科技有限公司，借款人杭州云帆贸易有限公司，借款本金20万元，2024年5月10日签署。",
            draft_date="2024年5月10日",
        )
    )
    slip_bytes = "银行转账电子回单：出借人：上海星河科技有限公司，借款人：杭州云帆贸易有限公司，转账18万元，2024年4月20日完成交付。".encode("utf-8")

    res, summaries = audit_uploaded_files(
        [("iou_complaint.docx", docx_bytes), ("bank_slip.txt", slip_bytes)],
        cause_of_action="民间借贷纠纷",
    )
    assert len(summaries) == 2
    assert any(c.conflict_type == "AMOUNT_MISMATCH" for c in res.conflicts)
    assert any(c.conflict_type == "DATE_INVERSION" for c in res.conflicts)
    assert len(res.timeline) == 2
    assert res.timeline[0].date == "2024-04-20"
    assert res.timeline[0].is_anomaly is True


def test_litigation_endpoints_and_10_endpoint_parity(tmp_path, monkeypatch):
    from domains.legal.security.audit_trail import LegalAuditTrail
    import domains.legal.api.routes.legal_chat as route_mod

    temp_trail = LegalAuditTrail(db_path=str(tmp_path / "phase11_audit.db"))
    monkeypatch.setattr(route_mod, "legal_audit_trail", temp_trail)

    with TestClient(app) as client:
        j_resp = client.post(
            "/legal/jurisdiction-check",
            headers={"X-Tenant-Id": "firm-p11", "X-User-Id": "partner-1"},
            json={
                "cause_of_action": "建设工程施工合同纠纷",
                "clause_text": "约定原告住所地法院管辖",
                "claim_amount": 600000000,
            },
        )
        assert j_resp.status_code == 200
        j_data = j_resp.json()
        assert j_data["exclusive_jurisdiction"] is True
        assert j_data["court_level"] == "中级人民法院"

        f_resp = client.post(
            "/legal/cross-check-files",
            headers={"X-Tenant-Id": "firm-p11", "X-User-Id": "partner-1"},
            data={"cause_of_action": "民间借贷纠纷"},
            files=[
                ("files", ("iou.txt", "借条：出借人张三，借款人李四，借款金额20万元，2024年5月10日。".encode("utf-8"), "text/plain")),
                ("files", ("slip.txt", "转账回单：出借人张三，借款人李四，转账18万元，2024年5月10日。".encode("utf-8"), "text/plain")),
            ],
        )
        assert f_resp.status_code == 200
        f_data = f_resp.json()
        assert len(f_data["files"]) == 2
        assert any(c["conflict_type"] == "AMOUNT_MISMATCH" for c in f_data["conflicts"])
        assert len(f_data["timeline"]) == 2

        audit_resp = client.get(
            "/legal/audit-trail",
            headers={"X-Tenant-Id": "firm-p11", "X-User-Id": "partner-1"},
        )
        actions = {e["action"] for e in audit_resp.json()["entries"]}
        assert {"JURISDICTION_CHECK", "CROSS_CHECK_FILES"} <= actions
        assert audit_resp.json()["chain_verification"]["valid"] is True

        wb_html = client.get("/legal/workbench").text

    repo_root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
    with open(os.path.join(repo_root, "domains", "legal", "README.md"), "r", encoding="utf-8") as f:
        readme_text = f.read()

    for ep in (
        "/legal/chat",
        "/legal/parse-file",
        "/legal/export-redline",
        "/legal/export-pleading",
        "/legal/calculate",
        "/legal/jurisdiction-check",
        "/legal/playbooks",
        "/legal/cross-check",
        "/legal/cross-check-files",
        "/legal/audit-trail",
    ):
        assert ep in wb_html
        assert ep in readme_text


def test_legal_adversarial_benchmark_62_cases_all_pass():
    report = LegalBenchmarkRunner().run_all()
    assert report.total_cases >= 62
    assert report.passed_cases == report.total_cases, [r for r in report.results if not r.passed]
    assert len(report.dimensions) >= 17
    assert report.overall_pass_rate == 1.0
