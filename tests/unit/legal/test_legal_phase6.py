"""
tests/unit/legal/test_legal_phase6.py
=====================================
Phase 6 法律智能体升级验证测试：
1. 离线 OCR 图像证据解析 (/legal/parse-file 上传 PNG 图像)
2. 纯图像扫描件 PDF 自动触发离线 OCR 回退管道
3. 神经符号混合裁判器 HybridLegalJudge（五维评分 + 伪造引文/废止旧法硬封顶）
4. CI 法律门禁 CLI (scripts/run_ci_eval.py --mode legal) 与 45 题基准 100% 通过
"""

from __future__ import annotations

import subprocess
import sys
from unittest.mock import AsyncMock, patch

import pytest
from starlette.testclient import TestClient

from app.main import app
from domains.legal.eval.legal_benchmark import LegalBenchmarkRunner
from domains.legal.eval.legal_judge import HybridLegalJudge
from domains.legal.registry.law_grounding import build_statute_registry_citations


def _make_sample_png_bytes(text: str = "IOU Loan 200000 RMB 2024-11-01") -> bytes:
    import fitz

    src = fitz.open()
    try:
        page = src.new_page(width=620, height=160)
        page.insert_text((30, 90), text, fontsize=28, fontname="helv")
        return page.get_pixmap(dpi=180).tobytes("png")
    finally:
        src.close()


def _make_scanned_image_only_pdf(png_bytes: bytes) -> bytes:
    import fitz

    doc = fitz.open()
    page = doc.new_page(width=620, height=200)
    page.insert_image(fitz.Rect(10, 20, 610, 160), stream=png_bytes)
    assert page.get_text("text").strip() == ""  # 确认纯图像扫描件无任何文本层
    data = doc.tobytes()
    doc.close()
    return data


def test_parse_file_endpoint_png_ocr():
    pytest.importorskip("fitz")
    pytest.importorskip("rapidocr_onnxruntime")
    png_bytes = _make_sample_png_bytes("IOU Loan 200000 RMB")
    with TestClient(app) as client:
        resp = client.post(
            "/legal/parse-file",
            files={"file": ("iou_photo.png", png_bytes, "image/png")},
        )
    assert resp.status_code == 200
    body = resp.json()
    assert body["ocr_used"] is True
    assert body["ocr_confidence"] is not None and body["ocr_confidence"] > 0.5
    assert "200000" in body["raw_text"]
    assert "离线 OCR 识别" in body["formatted_evidence_text"]


def test_parse_file_endpoint_scanned_image_pdf_auto_ocr():
    pytest.importorskip("fitz")
    pytest.importorskip("rapidocr_onnxruntime")
    png_bytes = _make_sample_png_bytes("Contract Payment 150000 RMB")
    scanned_pdf = _make_scanned_image_only_pdf(png_bytes)
    with TestClient(app) as client:
        resp = client.post(
            "/legal/parse-file",
            files={"file": ("scanned_contract.pdf", scanned_pdf, "application/pdf")},
        )
    assert resp.status_code == 200
    body = resp.json()
    assert body["page_count"] == 1
    assert body["ocr_used"] is True
    assert body["ocr_confidence"] is not None and body["ocr_confidence"] > 0.5
    assert "150000" in body["raw_text"]


@pytest.mark.asyncio
async def test_hybrid_legal_judge_deterministic_and_neuro_symbolic_ceiling():
    judge = HybridLegalJudge()
    ledger = build_statute_registry_citations("民间借贷纠纷")
    valid_cid = ledger[0]["citation_id"]

    # 1. 高质量完整报告
    good_report = (
        f"依据 [CITE:{valid_cid}] 及《中华人民共和国民法典》第六百七十九条、指导案例第72号，"
        "【争议焦点】借贷合意与交付构成要件成立。【三段论】原告已提交原件借条与银行转账回单"
        "（真实性、合法性、关联性完备），而非仅口头陈述。被告抗辩举证不足。本金200,000元，"
        "一审受理费4,300元，约定利率符合4倍LPR上限，诉讼时效未届满。"
        "【合规边界提示】本分析仅供参考，不构成执业律师正式法律意见。"
    )
    good_score = judge.score_deterministic(good_report, citation_ledger=ledger)
    assert good_score.overall_score >= 0.85
    assert good_score.hard_penalties == []

    # 2. 伪造 [CITE] + 误引已废止《合同法》：即使 mocked LLM 打满分，神经符号封顶依然强制压低 citation_faithfulness <= 0.30
    bad_report = "依据 [CITE:law_deadbeef] 及《合同法》第一百零七条判令被告赔偿。"
    llm_praise = {
        "citation_faithfulness": 1.0,
        "syllogism_rigor": 0.9,
        "evidence_discipline": 0.9,
        "quantitative_accuracy": 0.9,
        "adversarial_completeness": 0.95,
        "rationale": "LLM误判为完美报告",
    }
    with patch(
        "domains.legal.eval.legal_judge.ainvoke_legal_json",
        new=AsyncMock(return_value=(llm_praise, {})),
    ):
        hybrid_score = await judge.ascore_with_llm(bad_report, citation_ledger=ledger, contract_date="2024-01-01")

    assert hybrid_score.mode == "hybrid_llm"
    assert hybrid_score.citation_faithfulness <= 0.30
    assert any(p.startswith("FABRICATED_CITATION") for p in hybrid_score.hard_penalties)
    assert any(p.startswith("ABOLISHED_STATUTE") for p in hybrid_score.hard_penalties)


def test_legal_adversarial_benchmark_45_cases_and_ci_cli():
    report = LegalBenchmarkRunner().run_all()
    assert report.total_cases >= 45
    assert report.passed_cases == report.total_cases, [r for r in report.results if not r.passed]
    assert len(report.dimensions) >= 12
    assert report.overall_pass_rate == 1.0

    proc = subprocess.run(
        [sys.executable, "scripts/run_ci_eval.py", "--mode", "legal", "--threshold", "1.0"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
    )
    assert proc.returncode == 0, proc.stdout + "\n" + proc.stderr
    assert "100.00%" in proc.stdout
