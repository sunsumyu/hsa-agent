"""
tests/unit/legal/test_legal_phase3_4.py
=======================================
Phase 3 + Phase 4 法律智能体升级验证测试：
1. 真实 PDF / DOCX 二进制上传解析与动态公司主体/条款切片 (/legal/parse-file)
2. 原生 Word Track Changes (<w:del>/<w:ins>) + 批注 (comments.xml) 导出与回环提取 (/legal/export-redline)
3. 可逆 PII 脱敏网关集成至 ainvoke_legal_text（外发零原文泄漏，返回无损还原）
4. API 令牌鉴权 (401) 与案件伦理墙跨用户隔离 (403)
5. 30 题法律对抗式基准测试 100% 通过
"""

from __future__ import annotations

import io
import zipfile
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from starlette.testclient import TestClient

from app.core.memory.session_store import SessionStore
from app.main import app
from domains.legal.agents.llm_client import ainvoke_legal_text
from domains.legal.documents.document_parser import extract_text_from_bytes
from domains.legal.documents.redline_exporter import analyze_contract_redlines, build_redline_docx
from domains.legal.eval.legal_benchmark import LegalBenchmarkRunner
from domains.legal.security.case_isolation import LegalEthicalWallError, verify_case_access
from domains.legal.security.pii_guard import legal_pii_guard


def _make_sample_pdf_bytes() -> bytes:
    import fitz

    doc = fitz.open()
    p1 = doc.new_page()
    p1.insert_htmlbox(
        fitz.Rect(40, 40, 520, 400),
        (
            "<p>第一条 借款主体与金额：出借人：上海星河科技有限公司，"
            "借款人：杭州云帆贸易有限公司。借款本金20万元，2024年11月1日签署。</p>"
            "<p>第二条 利率约定：年利率36%，逾期按日千分之一计算违约金。</p>"
        ),
    )
    p2 = doc.new_page()
    p2.insert_htmlbox(
        fitz.Rect(40, 40, 520, 200),
        "<p>第三条 违约责任：甲方可随时单方解除合同，乙方押金一概不退。</p>",
    )
    data = doc.tobytes()
    doc.close()
    return data


def test_parse_file_endpoint_real_pdf_and_dynamic_entities():
    pytest.importorskip("fitz")
    pdf_bytes = _make_sample_pdf_bytes()
    with TestClient(app) as client:
        resp = client.post(
            "/legal/parse-file",
            files={"file": ("star_loan_contract.pdf", pdf_bytes, "application/pdf")},
        )
    assert resp.status_code == 200
    body = resp.json()
    assert body["page_count"] == 2
    assert body["file_ext"] == ".pdf"
    assert "上海星河科技有限公司" in body["parties"]
    assert "杭州云帆贸易有限公司" in body["parties"]
    assert "20 万元" in body["amount_str"]
    assert len(body["clauses"]) >= 3
    assert body["clauses"][-1]["page_num"] == 2


def test_redline_docx_ooxml_structure_and_roundtrip_extraction():
    contract = (
        "第一条 借款合同：甲方出借10万元给乙方，年利率36%。\n"
        "第二条 解除条款：甲方有权单方解除合同，押金一概不退。"
    )
    edits = analyze_contract_redlines(contract)
    assert len(edits) >= 4
    docx_bytes = build_redline_docx("测试借款合同", contract, edits)

    with zipfile.ZipFile(io.BytesIO(docx_bytes), "r") as zf:
        names = set(zf.namelist())
        assert {"[Content_Types].xml", "word/document.xml", "word/comments.xml", "word/styles.xml"}.issubset(names)
        doc_xml = zf.read("word/document.xml").decode("utf-8")
        comments_xml = zf.read("word/comments.xml").decode("utf-8")

    assert "<w:del " in doc_xml
    assert "<w:ins " in doc_xml
    assert "<w:commentReference " in doc_xml
    assert "第四百九十七条" in comments_xml

    extracted_text, page_count = extract_text_from_bytes("redline.docx", docx_bytes)
    assert page_count == 1
    assert "一年期LPR的四倍" in extracted_text
    assert "年利率36%" not in extracted_text  # 已删除的旧条款文本不应出现在当前生效文本中


def test_export_redline_endpoint_returns_docx():
    with TestClient(app) as client:
        resp = client.post(
            "/legal/export-redline",
            json={
                "title": "采购补充协议",
                "contract_text": "借款10万元，约定年利率36%，甲方可单方解除且押金一概不退。",
            },
        )
    assert resp.status_code == 200
    assert "wordprocessingml.document" in resp.headers["content-type"]
    assert resp.content[:2] == b"PK"


@pytest.mark.asyncio
async def test_llm_client_reversible_pii_guard_masks_outbound_and_restores_inbound(monkeypatch):
    monkeypatch.setenv("LEGAL_ENABLE_PII_GUARD", "1")
    captured_prompts = []

    async def _fake_ainvoke(messages):
        human_msg = messages[-1].content
        captured_prompts.append(human_msg)
        # 模型在回复中仅能看到脱敏占位符，并原样引用它们
        assert not legal_pii_guard.contains_raw_pii(human_msg)
        masked_id = next(tok for tok in human_msg.split() if tok.startswith("[PII_ID_"))
        return SimpleNamespace(
            content=f"经核验身份 {masked_id} 及联系方式有效。",
            usage_metadata={"input_tokens": 10, "output_tokens": 8},
        )

    fake_llm = MagicMock()
    fake_llm.ainvoke = AsyncMock(side_effect=_fake_ainvoke)

    with patch("app.infra.model_manager.model_manager.get_adaptive_llm", return_value=(fake_llm, "mock-legal-llm")):
        out_text, usage = await ainvoke_legal_text(
            "你是律师",
            "当事人身份证号 110101199001011234 ，手机号 13812345678 ，邮箱 bob@lawfirm.cn ，公司统一信用代码 91310000MA1FL8UX12 。",
        )

    assert len(captured_prompts) == 1
    assert "110101199001011234" not in captured_prompts[0]
    assert "13812345678" not in captured_prompts[0]
    assert out_text is not None and "110101199001011234" in out_text
    assert usage["pii_redacted_count"] == 4


def test_ethical_wall_and_api_token_enforcement(tmp_path, monkeypatch):
    # 1. 案件归属与伦理墙验证
    temp_store = SessionStore(db_path=str(tmp_path / "sessions.db"))
    temp_store.record_turn(
        "case-secret-99",
        "涉案保密并购合同",
        "分析完成",
        domain="legal",
        tenant_id="firm-alpha",
        user_id="partner-1",
    )
    verify_case_access("case-secret-99", tenant_id="firm-alpha", user_id="partner-1", store=temp_store)
    with pytest.raises(LegalEthicalWallError):
        verify_case_access("case-secret-99", tenant_id="firm-alpha", user_id="associate-2", store=temp_store)

    # 2. 路由层 401 鉴权与 403 伦理墙验证
    monkeypatch.setenv("LEGAL_API_AUTH_TOKEN", "top-secret-legal-token")
    with (
        patch("app.core.memory.session_store.session_store", temp_store),
        TestClient(app) as client,
    ):
        unauth = client.post(
            "/legal/parse-file",
            files={"file": ("note.txt", b"hello", "text/plain")},
        )
        assert unauth.status_code == 401

        forbidden = client.post(
            "/legal/chat",
            headers={
                "Authorization": "Bearer top-secret-legal-token",
                "X-Tenant-Id": "firm-alpha",
                "X-User-Id": "associate-2",
            },
            json={"thread_id": "case-secret-99", "message": "查看卷宗", "cause_of_action": "民商事综合纠纷"},
        )
        assert forbidden.status_code == 403


def test_legal_adversarial_benchmark_30_cases_all_pass():
    report = LegalBenchmarkRunner().run_all()
    assert report.total_cases >= 30
    assert report.passed_cases == report.total_cases, [r for r in report.results if not r.passed]
    assert report.overall_pass_rate == 1.0
