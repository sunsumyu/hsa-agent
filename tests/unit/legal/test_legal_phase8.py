"""
tests/unit/legal/test_legal_phase8.py
=====================================
Phase 8 法律智能体升级验证测试：
1. 多文档交叉审计（砍头息金额差额、主体背离、日期倒挂、利率/管辖冲突与构成要件覆盖度）
2. SHA-256 防篡改合规审计哈希链（租户/用户隔离查询、SQL 篡改检测）
3. POST /legal/cross-check 与 GET /legal/audit-trail 接口联调
4. 50 题对抗式基准评测（14 个维度 100% 通过）
"""

from __future__ import annotations

import sqlite3
from unittest.mock import patch

from starlette.testclient import TestClient

from app.main import app
from domains.legal.documents.cross_doc_auditor import CrossDocInput, audit_cross_documents
from domains.legal.eval.legal_benchmark import LegalBenchmarkRunner
from domains.legal.security.audit_trail import LegalAuditTrail


def test_cross_doc_auditor_detects_all_four_conflict_types_and_coverage():
    # 1. 砍头息金额差额 + 主体背离 + 日期倒挂 + 利率/仲裁冲突
    docs = [
        CrossDocInput(
            filename="loan_contract.txt",
            content="借款合同：出借人：上海星河科技有限公司，借款人：杭州云帆贸易有限公司，借款金额20万元，年利率10%，2024年5月10日签署，争议交由上海仲裁委员会仲裁。",
        ),
        CrossDocInput(
            filename="supplement_agreement.txt",
            content="补充协议：出借人：上海星河科技有限公司，借款人：杭州云帆贸易有限公司，借款金额20万元，年利率36%，2024年5月12日签署，争议向人民法院起诉。",
        ),
        CrossDocInput(
            filename="bank_transfer.txt",
            content="银行转账电子回单：付款人：南京大华实业有限公司，收款人：苏州蓝海科技有限公司，转账18万元，2024年4月1日完成交付。",
        ),
    ]
    res = audit_cross_documents(docs, cause_of_action="民间借贷纠纷")
    ctypes = {c.conflict_type for c in res.conflicts}
    assert {"AMOUNT_MISMATCH", "PARTY_MISMATCH", "DATE_INVERSION", "RATE_OR_CLAUSE_CONFLICT"}.issubset(ctypes)
    assert res.coverage_ratio > 0.5
    assert any(c.element_id == "actual_delivery" and c.covered for c in res.element_coverage)


def test_hash_chained_audit_trail_isolation_and_tamper_detection(tmp_path):
    db_path = str(tmp_path / "audit_trail.db")
    trail = LegalAuditTrail(db_path=db_path)

    e1 = trail.record(action="PARSE_FILE", tenant_id="firm-a", user_id="lawyer-1", detail="iou.pdf")
    e2 = trail.record(action="EXPORT_REDLINE", tenant_id="firm-a", user_id="lawyer-2", detail="contract.docx")
    e3 = trail.record(action="CROSS_CHECK", tenant_id="firm-b", user_id="lawyer-3", detail="audit.json")

    assert e1.prev_hash == "GENESIS"
    assert e2.prev_hash == e1.entry_hash
    assert e3.prev_hash == e2.entry_hash
    assert trail.verify_chain().valid is True

    # 租户/用户隔离查询
    q_a1 = trail.query(tenant_id="firm-a", user_id="lawyer-1")
    assert len(q_a1) == 1 and q_a1[0].action == "PARSE_FILE"

    # 直接篡改 SQLite 第 2 条记录 -> verify_chain() 精确定位 broken_at_seq == 2
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("UPDATE legal_audit_entries SET detail = 'FORGED_CONTRACT' WHERE seq = 2")
        conn.commit()
    finally:
        conn.close()

    ver = trail.verify_chain()
    assert ver.valid is False
    assert ver.broken_at_seq == 2


def test_cross_check_and_audit_trail_endpoints(tmp_path):
    temp_trail = LegalAuditTrail(db_path=str(tmp_path / "api_trail.db"))
    with (
        patch("domains.legal.api.routes.legal_chat.legal_audit_trail", temp_trail),
        TestClient(app) as client,
    ):
        r_cross = client.post(
            "/legal/cross-check",
            headers={"X-Tenant-Id": "firm-x", "X-User-Id": "user-y"},
            json={
                "cause_of_action": "民间借贷纠纷",
                "documents": [
                    {"filename": "iou.txt", "content": "张三向李四借款10万元，2024年3月1日出具借条。"},
                    {"filename": "slip.txt", "content": "张三向李四银行转账9万元，2024年3月1日电子回单。"},
                ],
            },
        )
        assert r_cross.status_code == 200
        body = r_cross.json()
        assert body["conflicts"][0]["conflict_type"] == "AMOUNT_MISMATCH"
        assert "第六百七十条" in body["conflicts"][0]["statute_basis"]

        r_trail = client.get(
            "/legal/audit-trail",
            headers={"X-Tenant-Id": "firm-x", "X-User-Id": "user-y"},
        )
        assert r_trail.status_code == 200
        t_body = r_trail.json()
        assert len(t_body["entries"]) == 1
        assert t_body["entries"][0]["action"] == "CROSS_CHECK"
        assert t_body["chain_verification"]["valid"] is True


def test_legal_adversarial_benchmark_50_cases_all_pass():
    report = LegalBenchmarkRunner().run_all()
    assert report.total_cases >= 50
    assert report.passed_cases == report.total_cases, [r for r in report.results if not r.passed]
    assert len(report.dimensions) >= 14
    assert report.overall_pass_rate == 1.0
