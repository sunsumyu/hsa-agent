# -*- coding: utf-8 -*-
"""通用文档工作空间、只读工具集、长短双模路由与法律 LLM 预算记账单测。"""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.core.documents import (
    DocumentStore,
    DocumentStructureMetadata,
    DocumentTable,
    document_store,
    get_document_table,
    read_document_pages,
    search_document,
)
from domains.legal.agents.llm_client import _enforce_input_token_budget, ainvoke_legal_text
from domains.legal.documents import parse_legal_text_document


def test_core_documents_has_zero_reverse_dependencies():
    """验证 app/core/documents 与 rag_fusion_ranker 不存在对 domains.* 的反向依赖。"""
    targets = [
        *Path("app/core/documents").glob("*.py"),
        Path("app/core/rag/rag_fusion_ranker.py"),
    ]
    for path in targets:
        text = path.read_text(encoding="utf-8")
        assert "from domains." not in text, f"{path} 存在反向依赖 from domains."
        assert "import domains." not in text, f"{path} 存在反向依赖 import domains."


def test_document_store_and_tools_end_to_end():
    """验证 DocumentStore 检索、限量翻页（最多5页）与结构化取表工具。"""
    pages = []
    for p in range(1, 9):
        if p == 4:
            pages.append(f"[第{p}页]\n第四章 违约责任\n逾期付款每日按万分之五计付违约金。")
        else:
            pages.append(f"[第{p}页]\n第{p}页常规条款正文内容。")
    raw_text = "\n\n".join(pages)
    structure = DocumentStructureMetadata(
        tables=[
            DocumentTable(
                table_index=1,
                table_number="表1 付款节点表",
                headers=["节点", "比例"],
                rows=[["签约", "30%"], ["验收", "70%"]],
                page_num=3,
                end_page=3,
                is_cross_page=False,
            )
        ],
        heading_outline=[{"level": 2, "title": "第四章 违约责任", "page_num": 4}],
    )

    stored = document_store.register("大型工程合同.pdf", raw_text, structure=structure)
    assert stored.page_count == 8

    # 1. search_document 命中第 4 页
    search_out = search_document.invoke({"doc_id": stored.doc_id, "query": "违约金", "top_k": 3})
    assert "第4页" in search_out
    assert "万分之五" in search_out

    # 2. read_document_pages 请求 1-8 页时强制截断为最多 5 页 (1-5 页)
    read_out = read_document_pages.invoke({"doc_id": stored.doc_id, "start_page": 1, "end_page": 8})
    assert "第1-5页" in read_out
    assert "最多 5 页上限截断" in read_out
    assert "[第5页]" in read_out
    assert "[第6页]" not in read_out

    # 3. get_document_table 渲染 Markdown 表格
    table_out = get_document_table.invoke({"doc_id": stored.doc_id, "table_index": 1})
    assert "表1 付款节点表" in table_out
    assert "| 节点 | 比例 |" in table_out
    assert "| 签约 | 30% |" in table_out


def test_progressive_context_dual_mode_routing():
    """验证短文档走 inline 直通，长文档自动切换为目录+摘要 progressive 模式。"""
    local_store = DocumentStore()
    short_doc = local_store.register("短借条.txt", "甲方出借给乙方人民币10万元。")
    short_ctx = local_store.build_progressive_context(short_doc.doc_id, inline_token_limit=6000)
    assert short_ctx["mode"] == "inline"
    assert short_ctx["context"] == short_doc.raw_text

    long_pages = "\n\n".join(
        f"[第{i}页]\n## 第{i}条 合同义务\n" + ("双方应当按照约定全面履行各自合同义务。" * 40)
        for i in range(1, 21)
    )
    long_doc = local_store.register("长总包合同.pdf", long_pages)
    long_ctx = local_store.build_progressive_context(long_doc.doc_id, inline_token_limit=6000)
    assert long_ctx["mode"] == "progressive"
    assert long_doc.doc_id in long_ctx["context"]
    assert "文档目录大纲" in long_ctx["context"]
    assert "read_document_pages" in long_ctx["context"]
    assert len(long_ctx["context"]) < len(long_pages) * 0.4


def test_parse_legal_document_registers_into_document_store():
    """验证 parse_legal_text_document 自动登记文档并返回可查询的 doc_id。"""
    parsed = parse_legal_text_document(
        "借款协议.txt",
        "[第1页]\n第一条 借款金额\n出借人向借款人出借人民币 50 万元。",
    )
    assert parsed.doc_id.startswith("doc_")
    cached = document_store.get(parsed.doc_id)
    assert cached is not None
    assert cached.filename == "借款协议.txt"


@pytest.mark.asyncio
async def test_legal_llm_input_budget_guard_and_usage_tracking():
    """验证法律 LLM 输入超限会确定性截断，且成功调用会统一写入 usage_tracker。"""
    from app.core.context.turn_history_compactor import estimate_tokens

    huge_prompt = ("合同条款正文：" + "违约责任条款内容。" * 400) + "\n结尾管辖条款。"
    trimmed, truncated = _enforce_input_token_budget("你是法律专家", huge_prompt, max_input_tokens=600)
    assert truncated is True
    assert "内容超预算已截断" in trimmed
    assert estimate_tokens("你是法律专家") + estimate_tokens(trimmed) <= 600

    mock_llm = MagicMock()
    mock_llm.ainvoke = AsyncMock(
        return_value=SimpleNamespace(
            content="审查结论：存在高危管辖陷阱。",
            usage_metadata={"input_tokens": 120, "output_tokens": 45},
        )
    )

    with patch("app.infra.model_manager.model_manager") as mock_mm, patch(
        "app.infra.usage_tracker.usage_tracker"
    ) as mock_ut:
        mock_mm.get_adaptive_llm.return_value = (mock_llm, "ppio-lightweight")
        text, usage = await ainvoke_legal_text("你是合同专家", "请审查该合同")

    assert text == "审查结论：存在高危管辖陷阱。"
    assert usage["model_id"] == "ppio-lightweight"
    assert usage["prompt"] == 120
    assert usage["completion"] == 45
    assert usage["input_truncated"] is False
    mock_ut.record_usage.assert_called_once_with("ppio-lightweight", 120, 45)
