# -*- coding: utf-8 -*-
"""可点击引文溯源台账、CitationStore 持久化与 API 查询接口单元测试。"""

from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.routes.misc import router as misc_router
from app.core.rag.citation_store import CitationStore
from domains.hsa.reporting.report_renderer import AuditReportRenderer
from domains.hsa.reporting.traceability_section_builder import build_citation_provenance_table


def test_citation_store_persists_and_reloads(tmp_path: Path):
    """验证 CitationStore 可写入落盘并在新实例重启加载后查回完整原文摘录。"""
    store_file = tmp_path / "citations_ledger.json"
    store1 = CitationStore(store_path=store_file)
    store1.save_many([
        {
            "citation_id": "law_abc12345",
            "source_type": "law_rag",
            "source_doc": "行政法规/医疗保障基金使用监督管理条例.pdf",
            "page_num": 6,
            "law_title": "医疗保障基金使用监督管理条例",
            "article_num": "第十五条",
            "snippet": "定点医药机构及其工作人员不得虚构医药服务项目。",
            "content_hash": "deadbeef1234",
        }
    ])
    assert store_file.exists()

    store2 = CitationStore(store_path=store_file)
    loaded = store2.get("law_abc12345")
    assert loaded is not None
    assert loaded["page_num"] == 6
    assert "虚构医药服务项目" in loaded["snippet"]


def test_provenance_table_renders_clickable_links_and_hides_internal_paths():
    """验证默认用户视图输出可点击 #cite:<id> 锚点，并屏蔽 policy_registry 与 configs/*.yaml。"""
    citations = [
        {
            "citation_id": "pol_b47226a6",
            "source_type": "policy_registry",
            "source_doc": "domains/hsa/configs/policy_registry.yaml",
            "section_path": "第十九条",
            "law_title": "医疗保障基金使用监督管理条例",
            "content_hash": "edfc71468625",
        }
    ]
    md = build_citation_provenance_table(citations)
    assert "[`pol_b47226a6`](#cite:pol_b47226a6)" in md
    assert "国家医保监管政策库" in md
    assert "policy_registry" not in md
    assert "configs/" not in md


def test_report_renderer_saves_citations_and_api_returns_detail(tmp_path: Path):
    """验证报告渲染自动写入 citation_store，且 GET /agent/citations/{id} 返回完整溯源详情。"""
    temp_store = CitationStore(store_path=tmp_path / "citations.json")
    app = FastAPI()
    app.include_router(misc_router)
    client = TestClient(app)

    with patch("app.core.rag.citation_store.citation_store", temp_store):
        renderer = AuditReportRenderer()
        report = renderer.render(
            user_question="排查虚构医药服务",
            llm_conclusion="依据 [CITE:law_99881122] 认定存在违规。",
            raw_data=[{"psn_no": "P001", "medfee_sumamt": 1200.0}],
            sql_query="SELECT psn_no, medfee_sumamt FROM fqz_gz_jzsj_all_ql",
            table_info="fqz_gz_jzsj_all_ql",
            total_amount=1200.0,
            finding_count=1,
            audit_metadata={
                "retrieved_citations": [
                    {
                        "citation_id": "law_99881122",
                        "source_type": "law_rag",
                        "source_doc": "行政法规/医疗保障基金使用监督管理条例.pdf",
                        "page_num": 8,
                        "law_title": "医疗保障基金使用监督管理条例",
                        "article_num": "第三十八条",
                        "snippet": "责令退回，处造成损失金额1倍以上2倍以下罚款。",
                        "content_hash": "112233445566",
                    }
                ]
            },
        )
        assert "[`law_99881122`](#cite:law_99881122)" in report.markdown

        resp = client.get("/agent/citations/law_99881122")
        assert resp.status_code == 200
        payload = resp.json()
        assert payload["ok"] is True
        assert payload["data"]["page_num"] == 8
        assert "1倍以上2倍以下罚款" in payload["data"]["snippet"]

        missing = client.get("/agent/citations/not_exist_999")
        assert missing.status_code == 404


def test_citation_resolves_to_real_knowledge_base_file_and_serves_pdf(tmp_path: Path):
    """验证引文台账与详情接口可映射到真实知识库文件，并通过文件端点安全预览 PDF。"""
    from urllib.parse import quote

    from app.core.rag.citation_store import resolve_knowledge_base_file

    kb_dir = tmp_path / "kb_files"
    kb_dir.mkdir()
    pdf_main = kb_dir / "医疗保障基金使用监督管理条例_2021.pdf"
    pdf_detail = kb_dir / "医疗保障基金使用监督管理条例实施细则_2026.pdf"
    pdf_main.write_bytes(b"%PDF-1.4\n%fake-main")
    pdf_detail.write_bytes(b"%PDF-1.4\n%fake-detail")

    assert resolve_knowledge_base_file(law_title="医疗保障基金使用监督管理条例", kb_dir=kb_dir) == pdf_main.name
    assert resolve_knowledge_base_file(law_title="医疗保障基金使用监督管理条例实施细则", kb_dir=kb_dir) == pdf_detail.name

    temp_store = CitationStore(store_path=tmp_path / "citations.json")
    temp_store.save_many([
        {
            "citation_id": "pol_b47226a6",
            "source_type": "policy_registry",
            "source_doc": "domains/hsa/configs/policy_registry.yaml",
            "page_num": 6,
            "section_path": "第十九条",
            "law_title": "医疗保障基金使用监督管理条例",
            "content_hash": "edfc71468625",
        }
    ])

    app = FastAPI()
    app.include_router(misc_router)
    client = TestClient(app)

    with patch("app.core.rag.citation_store.citation_store", temp_store), patch.dict(
        "os.environ", {"ARGUS_KB_FILES_DIR": str(kb_dir)}
    ):
        md = build_citation_provenance_table(
            [
                {
                    "citation_id": "pol_b47226a6",
                    "source_type": "policy_registry",
                    "source_doc": "domains/hsa/configs/policy_registry.yaml",
                    "page_num": 6,
                    "section_path": "第十九条",
                    "law_title": "医疗保障基金使用监督管理条例",
                    "content_hash": "edfc71468625",
                }
            ]
        )
        expected_url = f"/agent/knowledge-base/files/{quote(pdf_main.name)}#page=6"
        assert f"医疗保障基金使用监督管理条例 / 第6页 / 第十九条 <sup>[[第6页↗]]({expected_url})</sup>" in md
        assert "configs/" not in md

        detail_resp = client.get("/agent/citations/pol_b47226a6")
        assert detail_resp.status_code == 200
        detail_data = detail_resp.json()["data"]
        assert detail_data["source_file"] == pdf_main.name
        assert detail_data["file_url"] == expected_url

        file_resp = client.get(f"/agent/knowledge-base/files/{quote(pdf_main.name)}")
        assert file_resp.status_code == 200
        assert file_resp.headers["content-type"].startswith("application/pdf")
        assert "inline" in file_resp.headers.get("content-disposition", "")
        assert file_resp.content.startswith(b"%PDF-1.4")

        bad_resp = client.get("/agent/knowledge-base/files/..%5Csecret.pdf")
        assert bad_resp.status_code == 400

        not_found = client.get("/agent/knowledge-base/files/nonexistent.pdf")
        assert not_found.status_code == 404
