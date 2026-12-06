"""
tests/unit/legal/test_legal_phase12.py
======================================
Phase 12 法律智能体升级验证测试：
1. GuaranteeEvaluator（民法典686条一般保证推定、担保制度解释32条不明期间6个月、693条起诉vs催告、公司法15条关联/非关联决议与全资子公司豁免）
2. build_case_dossier_docx（全案工作册 .docx 汇集管辖、担保、4300元诉讼费、交叉矛盾时间轴与免责声明）
3. POST /legal/guarantee-check 与 POST /legal/export-dossier API 契约与 SHA-256 审计链
4. 工作台 UI 与 README 齐备全 12 个核心端点 + 68 题 18 维对抗基准 100% 通过
"""

from __future__ import annotations

import os

from starlette.testclient import TestClient

from app.main import app
from domains.legal.documents import (
    CaseDossierRequest,
    CrossDocInput,
    build_case_dossier_docx,
    extract_text_from_bytes,
)
from domains.legal.eval.legal_benchmark import LegalBenchmarkRunner
from domains.legal.gates import GuaranteeEvaluator


def test_guarantee_evaluator_civil_code_and_company_law():
    ev = GuaranteeEvaluator()

    silent = ev.evaluate(guarantee_clause="如债务人不履行到期债务，保证人愿意担保。")
    assert silent.guarantee_mode == "一般保证"
    assert silent.statutory_period_months == 6
    assert "DEFAULT_GENERAL_GUARANTEE_PRESUMPTION" in silent.risk_flags

    unclear = ev.evaluate(guarantee_clause="连带责任保证，直至主债务本息还清为止。")
    assert unclear.guarantee_mode == "连带责任保证"
    assert unclear.statutory_period_months == 6
    assert "UNCLEAR_GUARANTEE_PERIOD_DEFAULT_6M" in unclear.risk_flags

    # 一般保证：到期 2024-01-31 + 6 个月 = 2024-07-31；2024-08-05 仅催告未起诉主债务人 -> 届满免责
    gen_exp = ev.evaluate(
        guarantee_clause="一般保证",
        principal_due_date="2024-01-31",
        claim_date="2024-08-05",
        sued_principal_within_period=False,
        demanded_guarantor_within_period=True,
    )
    assert gen_exp.period_deadline == "2024-07-31"
    assert gen_exp.guarantee_expired is True
    assert "GENERAL_GUARANTEE_REQUIRES_LAWSUIT_NOT_DEMAND" in gen_exp.risk_flags

    # 连带责任保证：期间内已催告保证人 -> 未届满
    joint_ok = ev.evaluate(
        guarantee_clause="连带责任保证",
        principal_due_date="2024-01-31",
        claim_date="2024-08-05",
        demanded_guarantor_within_period=True,
    )
    assert joint_ok.guarantee_expired is False

    # 公司关联担保缺股东会决议 -> 无效风险
    rel_bad = ev.evaluate(
        guarantee_clause="连带责任保证",
        is_corporate_guarantor=True,
        is_related_party_guarantee=True,
        has_board_resolution=True,
        has_shareholder_resolution=False,
    )
    assert rel_bad.corporate_guarantee_valid is False
    assert "MISSING_SHAREHOLDER_RESOLUTION_RELATED_GUARANTEE" in rel_bad.risk_flags

    rel_ok = ev.evaluate(
        guarantee_clause="连带责任保证",
        is_corporate_guarantor=True,
        is_related_party_guarantee=True,
        has_shareholder_resolution=True,
    )
    assert rel_ok.corporate_guarantee_valid is True

    board_ok = ev.evaluate(
        guarantee_clause="连带责任保证",
        is_corporate_guarantor=True,
        is_related_party_guarantee=False,
        has_board_resolution=True,
    )
    assert board_ok.corporate_guarantee_valid is True

    sub_ok = ev.evaluate(
        guarantee_clause="连带责任保证",
        is_corporate_guarantor=True,
        is_wholly_owned_subsidiary=True,
    )
    assert sub_ok.corporate_guarantee_valid is True
    assert "EXEMPT_WHOLLY_OWNED_SUBSIDIARY_GUARANTEE" in sub_ok.risk_flags


def test_case_dossier_docx_packager():
    req = CaseDossierRequest(
        cause_of_action="民间借贷纠纷",
        facts_summary="借款本金20万元及保证责任核验。",
        claim_amount=200000.0,
        annual_rate_pct=24.0,
        contract_date="2023-09-01",
        guarantee_clause="担保人保证直至本息还清为止。",
        is_corporate_guarantor=True,
        is_related_party_guarantee=True,
        documents=[
            CrossDocInput(filename="iou.txt", content="借条：出借人上海星河科技有限公司，借款人杭州云帆贸易有限公司，借款金额20万元，2024年5月10日。"),
            CrossDocInput(filename="slip.txt", content="转账回单：出借人上海星河科技有限公司，借款人杭州云帆贸易有限公司，转账18万元，2024年5月10日。"),
        ],
    )
    docx_bytes, meta = build_case_dossier_docx(req)
    assert meta["litigation_fee"] == 4300.0
    assert meta["conflict_count"] >= 1
    assert meta["timeline_count"] == 2
    txt, _ = extract_text_from_bytes("dossier.docx", docx_bytes)
    for kw in ("全案诉讼风险与证据综合工作册", "4300.0", "一般保证", "AMOUNT_MISMATCH", "仅供参考"):
        assert kw in txt


def test_phase12_endpoints_workbench_and_readme_12_parity(tmp_path, monkeypatch):
    from domains.legal.security.audit_trail import LegalAuditTrail
    import domains.legal.api.routes.legal_chat as route_mod

    temp_trail = LegalAuditTrail(db_path=str(tmp_path / "phase12_audit.db"))
    monkeypatch.setattr(route_mod, "legal_audit_trail", temp_trail)

    with TestClient(app) as client:
        g_resp = client.post(
            "/legal/guarantee-check",
            headers={"X-Tenant-Id": "firm-p12", "X-User-Id": "lead-1"},
            json={
                "guarantee_clause": "如逾期不还承担担保责任。",
                "is_corporate_guarantor": True,
                "is_related_party_guarantee": True,
                "has_shareholder_resolution": False,
            },
        )
        assert g_resp.status_code == 200
        g_data = g_resp.json()
        assert g_data["guarantee_mode"] == "一般保证"
        assert g_data["corporate_guarantee_valid"] is False

        d_resp = client.post(
            "/legal/export-dossier",
            headers={"X-Tenant-Id": "firm-p12", "X-User-Id": "lead-1"},
            json={
                "cause_of_action": "民间借贷纠纷",
                "claim_amount": 200000,
                "guarantee_clause": "一般保证",
            },
        )
        assert d_resp.status_code == 200
        assert "wordprocessingml.document" in d_resp.headers["content-type"]
        txt, _ = extract_text_from_bytes("api_dossier.docx", d_resp.content)
        assert "全案诉讼风险与证据综合工作册" in txt

        audit_resp = client.get(
            "/legal/audit-trail",
            headers={"X-Tenant-Id": "firm-p12", "X-User-Id": "lead-1"},
        )
        actions = {e["action"] for e in audit_resp.json()["entries"]}
        assert {"GUARANTEE_CHECK", "EXPORT_DOSSIER"} <= actions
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
        "/legal/guarantee-check",
        "/legal/playbooks",
        "/legal/cross-check",
        "/legal/cross-check-files",
        "/legal/export-dossier",
        "/legal/audit-trail",
    ):
        assert ep in wb_html
        assert ep in readme_text


def test_legal_adversarial_benchmark_68_cases_all_pass():
    report = LegalBenchmarkRunner().run_all()
    assert report.total_cases >= 68
    assert report.passed_cases == report.total_cases, [r for r in report.results if not r.passed]
    assert len(report.dimensions) >= 18
    assert report.overall_pass_rate == 1.0
