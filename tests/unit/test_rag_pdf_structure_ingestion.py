# -*- coding: utf-8 -*-
"""通用 RAG PDF 结构化提取、图片说明保留与页码溯源贯通测试。"""

from pathlib import Path
from types import SimpleNamespace

import fitz

from app.core.memory.markdown_chunker import (
    chunk_paragraphs,
    preprocess_markdown_for_embedding,
    split_paragraphs_with_headings,
)
from app.core.memory.types.semantic import _build_semantic_chunk_item
from app.core.rag.citation_ledger import parse_citations_from_tool_output
from app.core.rag.rag_fusion_ranker import extract_file_content, render_rag_report


def _resolve_cjk_fontfile() -> str:
    for path in (
        "C:/Windows/Fonts/simhei.ttf",
        "C:/Windows/Fonts/simsun.ttc",
        "C:/Windows/Fonts/msyh.ttc",
    ):
        if Path(path).exists():
            return path
    return ""


def _build_sample_pdf(path: Path) -> None:
    fontfile = _resolve_cjk_fontfile()
    doc = fitz.open()
    try:
        for page_idx, body_lines in enumerate(
            [
                ["# 第一章 医保基金监管办法", "医保定点医疗机构应当严格核验参保人员身份。"],
                ["# 第二章 违规处理", "对骗取医保基金支出的机构，责令退回并处二倍罚款。"],
            ],
            start=1,
        ):
            page = doc.new_page(width=595, height=842)
            items = [
                (50, 40, "国家医保监管政策汇编（内部资料）", 9),
                (50, 150, body_lines[0], 12),
                (50, 185, body_lines[1], 10),
                (250, 790, f"第 {page_idx} 页", 9),
            ]
            for x, y, text, size in items:
                kwargs = {"fontsize": size}
                if fontfile:
                    kwargs["fontname"] = "cjk"
                    kwargs["fontfile"] = fontfile
                else:
                    kwargs["fontname"] = "china-s"
                page.insert_text(fitz.Point(x, y), text, **kwargs)

            if page_idx == 2:
                # 在第 2 页绘制带网格的表格与表标题
                page.insert_text(
                    fitz.Point(50, 260),
                    "表1 处罚标准对照表",
                    fontname="cjk" if fontfile else "china-s",
                    fontfile=fontfile or None,
                    fontsize=10,
                )
                x0, y0, col_w, row_h = 50, 280, 160, 26
                rows = [["违规情形", "处罚倍数"], ["欺诈骗保", "2倍至5倍"]]
                page.draw_rect(fitz.Rect(x0, y0, x0 + col_w * 2, y0 + row_h * 2), color=(0, 0, 0), width=1.0)
                page.draw_line(fitz.Point(x0 + col_w, y0), fitz.Point(x0 + col_w, y0 + row_h * 2), color=(0, 0, 0), width=1.0)
                page.draw_line(fitz.Point(x0, y0 + row_h), fitz.Point(x0 + col_w * 2, y0 + row_h), color=(0, 0, 0), width=1.0)
                for r_i, row in enumerate(rows):
                    for c_i, cell in enumerate(row):
                        page.insert_text(
                            fitz.Point(x0 + c_i * col_w + 6, y0 + r_i * row_h + 18),
                            cell,
                            fontname="cjk" if fontfile else "china-s",
                            fontfile=fontfile or None,
                            fontsize=10,
                        )

        doc.save(str(path))
    finally:
        doc.close()


def test_extract_file_content_pdf_strips_headers_and_preserves_pages(tmp_path: Path):
    """验证 extract_file_content 解析 PDF 时剥离页眉页脚、保留页码标记且补充 Markdown 表格。"""
    pdf_path = tmp_path / "policy.pdf"
    _build_sample_pdf(pdf_path)

    content = extract_file_content(str(pdf_path))
    assert "[第1页]" in content
    assert "[第2页]" in content
    assert "医保定点医疗机构应当严格核验参保人员身份" in content
    assert "国家医保监管政策汇编（内部资料）" not in content
    assert "表1 处罚标准对照表" in content
    assert "| 违规情形 | 处罚倍数 |" in content


def test_preprocess_markdown_keeps_image_caption_alt_text():
    """验证嵌入预处理保留 ![alt](url) 中的图片说明文本。"""
    cleaned = preprocess_markdown_for_embedding("参考流程如下：![图1 医保稽核流程图](https://example.com/a.png)")
    assert "图1 医保稽核流程图" in cleaned
    assert "https://example.com" not in cleaned


def test_chunk_and_semantic_item_propagate_page_metadata():
    """验证分页文本经 chunking 到 MemoryItem 元数据完整保留 page_num/end_page，且纯 Markdown 不污染。"""
    paged_text = (
        "[第1页]\n"
        "# 第一章 总则\n"
        "第一段内容在此。\n\n"
        "[第2页]\n"
        "第二段跨到第二页。\n"
    )
    paragraphs = split_paragraphs_with_headings(paged_text)
    assert [p["page_num"] for p in paragraphs] == [1, 2]

    chunks = chunk_paragraphs(paragraphs, chunk_tokens=500, overlap_tokens=50)
    assert len(chunks) == 1
    assert chunks[0]["page_num"] == 1
    assert chunks[0]["end_page"] == 2
    assert chunks[0]["is_cross_page"] is True

    item = _build_semantic_chunk_item(0, "监管办法.pdf", chunks[0], 0.9)
    assert item.metadata["page_num"] == 1
    assert item.metadata["end_page"] == 2
    assert item.metadata["is_cross_page"] is True

    plain_paragraphs = split_paragraphs_with_headings("# 标题\n普通纯文本内容")
    plain_chunks = chunk_paragraphs(plain_paragraphs, chunk_tokens=500, overlap_tokens=50)
    plain_item = _build_semantic_chunk_item(0, "notes.md", plain_chunks[0], 0.9)
    assert "page_num" not in plain_item.metadata


def test_render_rag_report_and_citation_ledger_roundtrip_page_num():
    """验证 render_rag_report 输出页码且 CitationLedger 可同时解析带页码与无页码格式。"""
    hits = [
        SimpleNamespace(
            content="对骗取医保基金支出的机构，处二倍以上五倍以下罚款。",
            metadata={"source": "医保条例.pdf", "heading_path": "第四章 法律责任", "page_num": 12},
        ),
        SimpleNamespace(
            content="旧格式无页码条文内容。",
            metadata={"source": "历史汇编.md", "heading_path": "附录"},
        ),
    ]
    report = render_rag_report(hits, expansion_count=1)
    assert "[来源: 医保条例.pdf | 第12页]" in report
    assert "[来源: 历史汇编.md]" in report

    records = parse_citations_from_tool_output("query_knowledge_base", report)
    assert len(records) == 2
    assert records[0].source_doc == "医保条例.pdf"
    assert records[0].page_num == 12
    assert records[1].source_doc == "历史汇编.md"
    assert records[1].page_num is None
