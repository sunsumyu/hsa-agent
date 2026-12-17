"""
tests/unit/test_law_rag_tools.py
================================
法规库检索工具的单元契约测试（mock HTTP，零网络依赖）：
覆盖命中渲染格式、分类过滤注入、空结果兜底、无效分类与连接失败降级。
"""

import json

import pytest

from domains.hsa.skills.federated import law_rag_tools


class _FakeResponse:
    def __init__(self, payload, status=200):
        self._payload = payload
        self.status_code = status

    def raise_for_status(self):
        if self.status_code >= 400:
            raise Exception(f"HTTP {self.status_code}")

    def json(self):
        return self._payload


class _FakeClient:
    """记录请求体并回放预设响应的最小 AsyncClient 替身"""

    def __init__(self, payload=None, error=None):
        self.payload = payload or {}
        self.error = error
        self.last_body = None

    async def post(self, url, json=None, **kwargs):
        self.last_body = json
        if self.error:
            raise self.error
        return _FakeResponse(self.payload)


def _hit(source="法律/中华人民共和国个人信息保护法_20210820_x.pdf", page=8, text="敏感个人信息处理应当取得个人的单独同意。"):
    return {"text": text, "score": 0.42, "source": source, "page_num": page,
            "page_num_accurate": True, "chunk_idx": 3}


@pytest.mark.unit
async def test_report_renders_source_page_and_content(monkeypatch):
    fake = _FakeClient(payload={"text_results": [_hit()], "table_results": []})
    monkeypatch.setattr(law_rag_tools, "_client", lambda: fake)

    report = await law_rag_tools.query_law_database.ainvoke({"query": "敏感个人信息 同意"})

    assert "【法规库检索报告" in report
    assert "[来源: 法律/中华人民共和国个人信息保护法_20210820_x.pdf | 第8页]" in report
    assert "单独同意" in report
    assert fake.last_body.get("source") is None  # 未传分类时请求体不带 source 过滤
    assert fake.last_body["mode"] == "hybrid"


@pytest.mark.unit
async def test_category_filter_injects_prefix(monkeypatch):
    fake = _FakeClient(payload={"text_results": [], "table_results": []})
    monkeypatch.setattr(law_rag_tools, "_client", lambda: fake)

    await law_rag_tools.query_law_database.ainvoke({"query": "骗保 处罚", "category": "司法解释"})

    assert fake.last_body["source"] == "司法解释/"


@pytest.mark.unit
async def test_invalid_category_rejected_without_http_call(monkeypatch):
    called = {"n": 0}

    class _NeverCalled(_FakeClient):
        async def post(self, *a, **kw):
            called["n"] += 1
            raise AssertionError("无效分类不应发起 HTTP 请求")

    monkeypatch.setattr(law_rag_tools, "_client", lambda: _NeverCalled())
    report = await law_rag_tools.query_law_database.ainvoke({"query": "x", "category": "部门规章"})

    assert "无效分类" in report and "部门规章" in report
    assert called["n"] == 0


@pytest.mark.unit
async def test_empty_results_fallback(monkeypatch):
    fake = _FakeClient(payload={"text_results": [], "table_results": []})
    monkeypatch.setattr(law_rag_tools, "_client", lambda: fake)

    report = await law_rag_tools.query_law_database.ainvoke({"query": "不存在的条文"})

    assert "未在法规库中找到相关条文" in report
    assert "司法解释" in report  # 兜底文案列出可用分类


@pytest.mark.unit
async def test_connection_failure_degrades_gracefully(monkeypatch):
    fake = _FakeClient(error=ConnectionError("All connection attempts failed"))
    monkeypatch.setattr(law_rag_tools, "_client", lambda: fake)

    report = await law_rag_tools.query_law_database.ainvoke({"query": "骗保"})

    assert "检索服务不可达" in report
    assert "LAW_RAG_BASE_URL" in report or "python.rpc_server.server" in report


@pytest.mark.unit
async def test_long_content_truncated(monkeypatch):
    long_text = "第X条 " + "很长的条文内容" * 200  # >600 字
    fake = _FakeClient(payload={"text_results": [_hit(text=long_text)], "table_results": []})
    monkeypatch.setattr(law_rag_tools, "_client", lambda: fake)

    report = await law_rag_tools.query_law_database.ainvoke({"query": "长条文"})

    assert "…" in report  # 截断标记
    assert report.count("很长的条文内容") * len("很长的条文内容") < len(long_text)  # 未全文回显


@pytest.mark.unit
async def test_structured_metadata_filters_forwarded(monkeypatch):
    fake = _FakeClient(payload={"text_results": [_hit()], "table_results": []})
    monkeypatch.setattr(law_rag_tools, "_client", lambda: fake)

    await law_rag_tools.query_law_database.ainvoke({
        "query": "违约金调减",
        "category": "司法解释",
        "doc_domain": "民商合同",
        "doc_title": "商品房买卖合同",
        "chapter": "第三章",
        "concept_tags": "法律责任",
    })

    body = fake.last_body
    assert body["source"] == "司法解释/"
    assert body["filters"] == {
        "doc_domain": "民商合同",
        "doc_title": "商品房买卖合同",
        "chapter": "第三章",
        "concept_tags": "法律责任",
    }


@pytest.mark.unit
async def test_filter_relaxation_fallback_relaxes_to_domain_then_global(monkeypatch):
    """细粒度过滤零命中时，自动按 doc_domain -> 无过滤（仍保留服务侧现行有效）降级。"""
    recorded_bodies = []

    class _SeqClient:
        async def post(self, url, json=None):
            recorded_bodies.append(json)
            # 第 1 次（细粒度 doc_title+doc_domain）空；第 2 次（仅 doc_domain）空；第 3 次（全库）命中
            if len(recorded_bodies) < 3:
                return _FakeResponse({"text_results": [], "table_results": []})
            return _FakeResponse({"text_results": [_hit()], "table_results": []})

    monkeypatch.setattr(law_rag_tools, "_client", lambda: _SeqClient())

    report = await law_rag_tools.query_law_database.ainvoke({
        "query": "租赁合同解除",
        "doc_domain": "民商合同",
        "doc_title": "不存在的法规名",
    })

    assert len(recorded_bodies) == 3
    assert recorded_bodies[0]["filters"] == {"doc_domain": "民商合同", "doc_title": "不存在的法规名"}
    assert recorded_bodies[1]["filters"] == {"doc_domain": "民商合同"}
    assert "filters" not in recorded_bodies[2]
    assert "[过滤降级]" in report
    assert "[CITE:" in report


@pytest.mark.unit
async def test_cross_law_identity_badge_and_anti_stitching_instruction(monkeypatch):
    """多部法规相似条款命中时，报告必须展示各自法规身份徽章并附带防跨法串数字声明。"""
    hits = [
        {
            "text": "承租人拖欠租金累计达6个月的，出租人可以解除合同。",
            "score": 0.91,
            "source": "司法解释/最高法城镇房屋租赁解释.pdf",
            "page_num": 3,
            "metadata": {
                "doc_title": "最高人民法院关于审理城镇房屋租赁合同纠纷案件具体应用法律若干问题的解释",
                "version_date": "2020-12-29",
                "hierarchy_path": "第二部分 > 合同解除",
            },
        },
        {
            "text": "承租人无正当理由未支付或者迟延支付租金的，出租人可以请求承租人在合理期限内支付；逾期不支付的，出租人可以解除合同。",
            "score": 0.88,
            "source": "法律/中华人民共和国民法典.pdf",
            "page_num": 142,
            "metadata": {
                "doc_title": "中华人民共和国民法典",
                "version_date": "2020-05-28",
                "hierarchy_path": "第三编 合同 > 第十四章 租赁合同 > 第七百二十二条",
            },
        },
    ]
    fake = _FakeClient(payload={"text_results": hits, "table_results": []})
    monkeypatch.setattr(law_rag_tools, "_client", lambda: fake)

    report = await law_rag_tools.query_law_database.ainvoke({"query": "欠租解除合同"})

    assert "法规: 最高人民法院关于审理城镇房屋租赁合同纠纷案件具体应用法律若干问题的解释" in report
    assert "版本: 2020-12-29" in report
    assert "层级: 第二部分 > 合同解除" in report
    assert "法规: 中华人民共和国民法典" in report
    assert "版本: 2020-05-28" in report
    assert "严禁跨法规合并或混用数字" in report


@pytest.mark.unit
async def test_low_rerank_score_renders_low_confidence_warning(monkeypatch):
    """Top-1 精排分低于 0.15 时，报告必须附带低置信度提示以引导重查或反问澄清。"""
    low_hit = _hit(text="合伙企业财产份额转让相关条款。")
    low_hit["metadata"] = {"doc_title": "中华人民共和国合伙企业法", "rerank_score": 0.028}
    fake = _FakeClient(payload={"text_results": [low_hit], "table_results": []})
    monkeypatch.setattr(law_rag_tools, "_client", lambda: fake)

    report = await law_rag_tools.query_law_database.ainvoke({"query": "转账记录告还钱对方说是合伙出资"})

    assert "⚠️ [低置信度: 0.028]" in report
    assert "doc_title/doc_domain" in report


@pytest.mark.unit
async def test_query_law_via_local_adapter_and_backend_env(monkeypatch):
    """本地 RagPdfIndexAdapter 路径应复用共享检索管道并输出标准 [CITE:xxx] 报告。"""
    from app.core.memory.base import MemoryItem

    calls = []

    class _FakeLocalAdapter:
        async def search_hybrid_expanded(self, query: str, **kwargs):
            calls.append((query, kwargs))
            return [
                MemoryItem(
                    content="第一百七十一条 当事人不服地方人民法院第一审判决的，有权在判决书送达之日起十五日内向上一级人民法院提起上诉。",
                    memory_type="semantic",
                    score=0.91,
                    metadata={
                        "source": "法律/中华人民共和国民事诉讼法_20230901_abc.pdf",
                        "page_num": 36,
                        "doc_title": "中华人民共和国民事诉讼法",
                        "version_date": "2023-09-01",
                        "hierarchy_path": "第二编 审判程序 > 第十四章 第二审程序",
                        "rerank_score": 0.91,
                    },
                )
            ]

    monkeypatch.setattr(law_rag_tools, "_get_local_law_adapter", lambda: _FakeLocalAdapter())
    report = await law_rag_tools.query_law_via_local_adapter("一审民事判决上诉期限", top_k=3, category="法律")
    assert "[CITE:" in report
    assert "中华人民共和国民事诉讼法" in report
    assert "第36页" in report
    assert calls[0][1]["limit"] == 3
    assert calls[0][1]["source_filter"] == "法律/"
    assert calls[0][1]["enable_legal_guard"] is True

    # 通过 LAW_RAG_BACKEND=local 时 query_law_database 走本地适配器而不发 HTTP
    monkeypatch.setenv("LAW_RAG_BACKEND", "local")
    monkeypatch.setattr(
        law_rag_tools,
        "_client",
        lambda: (_ for _ in ()).throw(AssertionError("LAW_RAG_BACKEND=local 不应走 HTTP")),
    )
    report2 = await law_rag_tools.query_law_database.ainvoke({"query": "上诉期限", "top_k": 2})
    assert "中华人民共和国民事诉讼法" in report2


@pytest.mark.unit
async def test_law_grounding_prefers_local_adapter_when_index_available(monkeypatch):
    """法律推理主链路 retrieve_grounded_statutes 在本地索引就绪时优先走共享适配器。"""
    from domains.legal.registry import law_grounding

    monkeypatch.setenv("LEGAL_ENABLE_LAW_RAG", "1")
    monkeypatch.setattr(law_rag_tools, "has_local_law_index", lambda: True)

    async def _fake_local(query: str, *, top_k: int = 5, category=None):
        return (
            "【法规库检索报告 - 「民间借贷」 Top 1 条命中】\n"
            "1. [CITE:law_1234abcd] [法规: 最高法民间借贷规定 | 来源: 司法解释/民间借贷_20201229.pdf | 第5页] | [哈希: aabbccdd]\n"
            "   条文: 出借人请求借款人按照合同约定利率支付利息的，人民法院应予支持，但是双方约定的利率超过合同成立时一年期贷款市场报价利率四倍的除外。\n"
        )

    monkeypatch.setattr(law_rag_tools, "query_law_via_local_adapter", _fake_local)
    ctx, ledger = await law_grounding.retrieve_grounded_statutes("民间借贷纠纷", "利息上限多少", top_k=3)
    assert "最高法民间借贷规定" in ctx or "一年期贷款市场报价利率四倍" in ctx
    assert any(item.get("source_type") == "law_rag" for item in ledger)
