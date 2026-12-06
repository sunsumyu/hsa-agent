# -*- coding: utf-8 -*-
"""法律/合同类文档结构化还原与元信息保留单元测试。"""

from pathlib import Path
from typing import List, Tuple

import fitz

from domains.legal.documents import (
    extract_document_with_metadata,
    parse_legal_text_document,
    split_contract_clauses,
)


def _resolve_cjk_fontfile() -> str:
    """探测 Windows 可用中文字体，确保 PyMuPDF 写入并回读中文文本稳定无乱码。"""
    candidates = [
        "C:/Windows/Fonts/simhei.ttf",
        "C:/Windows/Fonts/simsun.ttc",
        "C:/Windows/Fonts/msyh.ttc",
    ]
    for path in candidates:
        if Path(path).exists():
            return path
    return ""


def _draw_bordered_table(
    page: fitz.Page,
    x0: float,
    y0: float,
    col_widths: List[float],
    row_height: float,
    rows: List[List[str]],
    fontname: str,
    fontfile: str,
) -> None:
    """在 PDF 页面上绘制带完整网格线的结构化表格。"""
    total_w = sum(col_widths)
    total_h = row_height * len(rows)
    page.draw_rect(fitz.Rect(x0, y0, x0 + total_w, y0 + total_h), color=(0, 0, 0), width=1.0)

    cur_x = x0
    for w in col_widths[:-1]:
        cur_x += w
        page.draw_line(fitz.Point(cur_x, y0), fitz.Point(cur_x, y0 + total_h), color=(0, 0, 0), width=1.0)

    for r_idx in range(1, len(rows)):
        y = y0 + r_idx * row_height
        page.draw_line(fitz.Point(x0, y), fitz.Point(x0 + total_w, y), color=(0, 0, 0), width=1.0)

    for r_idx, row in enumerate(rows):
        cur_x = x0
        baseline_y = y0 + r_idx * row_height + row_height * 0.68
        for c_idx, cell in enumerate(row):
            kwargs = {"fontsize": 10}
            if fontfile:
                kwargs["fontname"] = "cjk"
                kwargs["fontfile"] = fontfile
            else:
                kwargs["fontname"] = fontname
            page.insert_text(fitz.Point(cur_x + 6, baseline_y), cell, **kwargs)
            cur_x += col_widths[c_idx]


def _insert_lines(
    page: fitz.Page,
    items: List[Tuple[float, float, str, float]],
    fontfile: str,
) -> None:
    """在页面指定坐标写入文本行。"""
    for x, y, text, size in items:
        kwargs = {"fontsize": size}
        if fontfile:
            kwargs["fontname"] = "cjk"
            kwargs["fontfile"] = fontfile
        else:
            kwargs["fontname"] = "china-s"
        page.insert_text(fitz.Point(x, y), text, **kwargs)


def _build_multi_page_contract_pdf() -> bytes:
    """构造 3 页真实中文合同 PDF，包含页眉/页脚、章/节/条、跨页条款、表格与续表、图注及脚注。"""
    fontfile = _resolve_cjk_fontfile()
    doc = fitz.open()
    try:
        # 第 1 页 (A4: 595 x 842)
        p1 = doc.new_page(width=595, height=842)
        _insert_lines(
            p1,
            [
                (50, 40, "华东医药设备采购合同（绝密件）", 9),  # 页眉 (y1 <= 101)
                (50, 140, "第一章 总则", 13),
                (50, 175, "第一节 合同主体与标的", 12),
                (50, 210, "第一条 双方主体信息", 11),
                (50, 235, "甲方：星河医疗科技有限公司，统一社会信用代码 91310000MA1K。", 10),
                (50, 265, "第二条 采购价款与跨页履行约定", 11),
                (50, 290, "本合同总价款为人民币 120 万元整，具体付款节点由双方共同遵守。", 10),
                (50, 660, "① 本条款所称工作日不包括法定节假日。", 9),  # 脚注 (y0 >= 631)
                (240, 790, "第 1 页 / 共 3 页", 9),  # 页脚 (y0 >= 740)
            ],
            fontfile,
        )

        # 第 2 页：第二条跨页延续 + 第三条不跨页起始 + 表1
        p2 = doc.new_page(width=595, height=842)
        _insert_lines(
            p2,
            [
                (50, 40, "华东医药设备采购合同（绝密件）", 9),  # 重复页眉
                (50, 130, "乙方应在收到首付款后十五日内完成设备交付及安装调试。", 10),  # 第二条跨页正文
                (50, 175, "第三条 付款计划与违约责任", 11),
                (50, 200, "逾期付款每日按应付未付金额的万分之五计付违约金。", 10),
                (50, 520, "表1 付款计划表", 11),
                (50, 720, "图1 设备交付验收流程图", 10),
                (240, 790, "第 2 页 / 共 3 页", 9),
            ],
            fontfile,
        )
        _draw_bordered_table(
            p2,
            x0=50,
            y0=545,
            col_widths=[120, 140, 160],
            row_height=28,
            rows=[
                ["期次", "付款条件", "金额（万元）"],
                ["第一期", "合同签订后5日内", "60"],
                ["第二期", "设备验收合格后", "40"],
            ],
            fontname="china-s",
            fontfile=fontfile,
        )

        # 第 3 页：跨页续表 + 第四条
        p3 = doc.new_page(width=595, height=842)
        _insert_lines(
            p3,
            [
                (50, 40, "华东医药设备采购合同（绝密件）", 9),
                (50, 115, "续表1 付款计划表", 11),
            ],
            fontfile,
        )
        _draw_bordered_table(
            p3,
            x0=50,
            y0=135,
            col_widths=[120, 140, 160],
            row_height=28,
            rows=[
                ["期次", "付款条件", "金额（万元）"],
                ["第三期", "质保期满一年后", "20"],
            ],
            fontname="china-s",
            fontfile=fontfile,
        )
        _insert_lines(
            p3,
            [
                (50, 280, "第四条 争议解决", 11),
                (50, 305, "因本合同引起的争议，由合同签订地人民法院管辖。", 10),
                (240, 790, "第 3 页 / 共 3 页", 9),
            ],
            fontfile,
        )
        return doc.tobytes()
    finally:
        doc.close()


def test_pdf_full_structure_extraction_and_cross_page_clauses():
    """验证 PDF 页眉页脚剥离、章/节/条层级、跨页条款、跨页续表、脚注与图注还原。"""
    pdf_bytes = _build_multi_page_contract_pdf()
    text, page_count, meta = extract_document_with_metadata("采购合同.pdf", pdf_bytes)
    assert page_count == 3

    parsed = parse_legal_text_document(
        "采购合同.pdf",
        text,
        page_count=page_count,
        structure=meta.get("structure"),
    )

    # 1. 页眉与页脚被识别并保留在 structure.pages 中，且不污染条款正文
    assert parsed.structure is not None
    assert len(parsed.structure.pages) == 3
    assert any("华东医药设备采购合同" in h for h in parsed.structure.pages[0].headers)
    assert any("第 1 页" in f for f in parsed.structure.pages[0].footers)
    for clause in parsed.clauses:
        assert "华东医药设备采购合同（绝密件）" not in clause.body
        assert "第 1 页 / 共 3 页" not in clause.body

    # 2. 合同章/节/条层级路径与条号
    clause_map = {c.article_num or c.heading: c for c in parsed.clauses}
    c1 = clause_map["第一条"]
    assert c1.chapter == "第一章 总则"
    assert c1.section == "第一节 合同主体与标的"
    assert c1.heading_path == "第一章 总则 > 第一节 合同主体与标的 > 第一条 双方主体信息"
    assert c1.start_page == 1
    assert c1.end_page == 1
    assert c1.is_cross_page is False

    # 3. 第二条跨第1-2页，第三条因附带续表跨第2-3页，而第一条与第四条各自单页闭合
    c2 = clause_map["第二条"]
    assert c2.start_page == 1
    assert c2.end_page == 2
    assert c2.is_cross_page is True
    assert "设备交付及安装调试" in c2.body

    c3 = clause_map["第三条"]
    assert c3.start_page == 2
    assert c3.end_page == 3
    assert c3.is_cross_page is True

    c4 = clause_map["第四条"]
    assert c4.start_page == 3
    assert c4.end_page == 3
    assert c4.is_cross_page is False

    # 4. 表格编号、表头与跨页续表合并
    assert len(parsed.structure.tables) == 1
    tbl = parsed.structure.tables[0]
    assert "表1 付款计划表" in tbl.table_number
    assert tbl.headers == ["期次", "付款条件", "金额（万元）"]
    assert len(tbl.rows) == 3
    assert tbl.rows[2][0] == "第三期"
    assert tbl.page_num == 2
    assert tbl.end_page == 3
    assert tbl.is_cross_page is True

    # 5. 脚注与图注提取
    assert any("①" in note and "法定节假日" in note for note in parsed.structure.footnotes)
    assert any("图1" in cap and "验收流程图" in cap for cap in parsed.structure.captions)

    # 6. model_dump 可正常 JSON 序列化
    dumped = parsed.model_dump()
    assert dumped["structure"]["tables"][0]["is_cross_page"] is True
    assert "文档结构还原" in dumped["formatted_evidence_text"]


def test_non_cross_page_boundary_on_new_page_heading():
    """验证前一页末尾条款结束、下一页首行即新条款时，不会误判为跨页。"""
    text = (
        "[第1页]\n"
        "第一章 借款约定\n"
        "第一条 借款金额\n"
        "借款本金为人民币 50 万元。\n\n"
        "[第2页]\n"
        "第二条 借款期限\n"
        "借款期限为十二个月。"
    )
    clauses = split_contract_clauses(text)
    assert len(clauses) == 2
    assert clauses[0].article_num == "第一条"
    assert clauses[0].start_page == 1
    assert clauses[0].end_page == 1
    assert clauses[0].is_cross_page is False

    assert clauses[1].article_num == "第二条"
    assert clauses[1].chapter == "第一章 借款约定"
    assert clauses[1].start_page == 2
    assert clauses[1].end_page == 2
    assert clauses[1].is_cross_page is False


def test_markdown_h1_h6_and_table_structure_extraction():
    """验证纯文本/Markdown 输入的 H1-H6 标题大纲、表编号与管道表格提取。"""
    md_text = (
        "# 一、买卖合同主协议\n"
        "## 1.1 货款结算方式\n"
        "### 1.1.1 分期明细\n"
        "表2 货款分期支付表\n"
        "| 节点 | 比例 | 金额 |\n"
        "| --- | --- | --- |\n"
        "| 签约 | 30% | 30万 |\n"
        "| 终验 | 70% | 70万 |\n"
        "图2 物流签收单样本\n"
        "注1：以上金额均为含税价。\n"
    )
    parsed = parse_legal_text_document("买卖补充协议.md", md_text)
    assert parsed.structure is not None
    levels = [item["level"] for item in parsed.structure.heading_outline]
    assert levels[:3] == [1, 2, 3]
    assert len(parsed.structure.tables) == 1
    assert parsed.structure.tables[0].table_number == "表2 货款分期支付表"
    assert parsed.structure.tables[0].headers == ["节点", "比例", "金额"]
    assert len(parsed.structure.tables[0].rows) == 2
    assert parsed.structure.captions == ["图2 物流签收单样本"]
    assert parsed.structure.footnotes == ["注1：以上金额均为含税价。"]
