"""
tests/unit/legal/test_legal_phase10.py
======================================
Phase 10 法律智能体交付收口验证测试：
1. 纯标准库 OOXML 四类规范法律文书 (.docx) 生成、诉讼费/4倍LPR风险内嵌与无损还原
2. POST /legal/export-pleading 端点与 SHA-256 防篡改审计链联动
3. 工作台 UI 全 8 端点挂载齐备 + domains/legal/README.md 架构文档齐备
4. 56 题 16 维度对抗基准测试 100% 通过
"""

from __future__ import annotations

import io
import os
import zipfile

from starlette.testclient import TestClient

from app.main import app
from domains.legal.documents import (
    PartyInfo,
    PleadingRequest,
    build_pleading_docx,
    extract_text_from_bytes,
)
from domains.legal.eval.legal_benchmark import LegalBenchmarkRunner


def test_pleading_exporter_generates_valid_docx_for_all_4_types():
    expected_titles = {
        "complaint": "民 事 起 诉 状",
        "defense": "民 事 答 辩 状",
        "demand_letter": "商 事 催 告 律 师 函",
        "legal_memo": "法 律 分 析 工 作 底 稿",
    }
    for doc_type, expected_title in expected_titles.items():
        req = PleadingRequest(
            doc_type=doc_type,
            cause_of_action="民间借贷纠纷",
            plaintiff=PartyInfo(name="上海星河科技有限公司", identifier="91310000MA1FL0001X"),
            defendant=PartyInfo(name="杭州云帆贸易有限公司", address="杭州市西湖区"),
            claim_amount=200000.0,
            annual_rate_pct=24.0,
            contract_date="2023-09-01",
            facts_and_reasons="借款本金20万元逾期未还。",
        )
        docx_bytes, meta = build_pleading_docx(req)
        assert meta["doc_type"] == doc_type
        assert meta["litigation_fee"] == 4300.0
        assert meta["preservation_fee"] == 1520.0

        with zipfile.ZipFile(io.BytesIO(docx_bytes), "r") as zf:
            names = set(zf.namelist())
            assert {"[Content_Types].xml", "word/document.xml", "word/styles.xml"} <= names

        extracted, _ = extract_text_from_bytes(f"{doc_type}.docx", docx_bytes)
        assert expected_title in extracted
        assert "4300.0" in extracted
        assert "利率上限合规提示" in extracted
        assert "仅供参考" in extracted


def test_export_pleading_api_endpoint_and_audit_trail(tmp_path, monkeypatch):
    from domains.legal.security.audit_trail import LegalAuditTrail
    import domains.legal.api.routes.legal_chat as route_mod

    temp_trail = LegalAuditTrail(db_path=str(tmp_path / "phase10_audit.db"))
    monkeypatch.setattr(route_mod, "legal_audit_trail", temp_trail)

    with TestClient(app) as client:
        resp = client.post(
            "/legal/export-pleading",
            headers={"X-Tenant-Id": "firm-p10", "X-User-Id": "counsel-1"},
            json={
                "doc_type": "complaint",
                "cause_of_action": "民间借贷纠纷",
                "claim_amount": 200000,
                "facts_and_reasons": "2024年借款20万元到期未还。",
            },
        )
        assert resp.status_code == 200
        assert "wordprocessingml.document" in resp.headers["content-type"]
        assert resp.headers["x-legal-doc-type"] == "complaint"
        assert resp.headers["x-legal-litigation-fee"] == "4300.0"

        extracted, _ = extract_text_from_bytes("api_complaint.docx", resp.content)
        assert "民 事 起 诉 状" in extracted

        audit_resp = client.get(
            "/legal/audit-trail",
            headers={"X-Tenant-Id": "firm-p10", "X-User-Id": "counsel-1"},
        )
        assert audit_resp.status_code == 200
        data = audit_resp.json()
        assert data["chain_verification"]["valid"] is True
        assert any(e["action"] == "EXPORT_PLEADING" for e in data["entries"])


def test_workbench_and_readme_document_all_8_endpoints():
    repo_root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
    readme_path = os.path.join(repo_root, "domains", "legal", "README.md")
    assert os.path.exists(readme_path)
    with open(readme_path, "r", encoding="utf-8") as f:
        readme_text = f.read()

    with TestClient(app) as client:
        wb_html = client.get("/legal/workbench").text

    for ep in (
        "/legal/chat",
        "/legal/parse-file",
        "/legal/export-redline",
        "/legal/export-pleading",
        "/legal/calculate",
        "/legal/playbooks",
        "/legal/cross-check",
        "/legal/audit-trail",
    ):
        assert ep in wb_html
        assert ep in readme_text


def test_legal_adversarial_benchmark_56_cases_all_pass():
    report = LegalBenchmarkRunner().run_all()
    assert report.total_cases >= 56
    assert report.passed_cases == report.total_cases, [r for r in report.results if not r.passed]
    assert len(report.dimensions) >= 16
    assert report.overall_pass_rate == 1.0
