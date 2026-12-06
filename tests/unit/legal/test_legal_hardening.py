"""
tests/unit/legal/test_legal_hardening.py
========================================
Phase 1 + Phase 2 法律智能体核心加固回归测试：
1. 历史 LPR 查表与变相费用穿透计算 (UsuryEvaluator + lpr_table)
2. 诉讼时效民法典第 718 条修正与 LegalLogicGate 真实日期/利率门禁联动
3. EstoppelDetector 四类互斥诉请检测
4. PrecedentRegistry 跨案由零污染
5. 法源 RAG 检索整合、引文账本 [CITE:xxx] 防伪校验与合规免责声明
6. 多争议焦点辩论、默认案由兜底与降级提示透明度
"""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest
from langgraph.checkpoint.memory import MemorySaver

from domains.legal.api.legal_stream_coordinator import LegalStreamCoordinator
from domains.legal.agents.fact_extractor import extract_case_metrics
from domains.legal.gates.estoppel_detector import EstoppelDetector
from domains.legal.gates.legal_logic_gate import LegalLogicGate
from domains.legal.gates.limitation_calculator import LimitationCalculator
from domains.legal.gates.lpr_table import get_lpr_for_date
from domains.legal.gates.usury_evaluator import UsuryEvaluator
from domains.legal.graph import dialectic_node
from domains.legal.registry.law_grounding import (
    audit_and_append_citations,
    retrieve_grounded_statutes,
)
from domains.legal.registry.precedent_registry import precedent_registry
from domains.legal.state.case_state import DisputeFocus, EvidenceItem


def test_historical_lpr_lookup():
    assert get_lpr_for_date("2020-05-01") == (0.0385, "2020-04-20")
    assert get_lpr_for_date("2023-09-15") == (0.0345, "2023-08-21")
    assert get_lpr_for_date("2024-11-01") == (0.0310, "2024-10-21")
    assert get_lpr_for_date("2025-06-01") == (0.0300, "2025-05-20")
    assert get_lpr_for_date(None) == (0.0300, "2025-05-20")


def test_usury_evaluator_date_lookup_and_disguised_fee_penetration():
    evaluator = UsuryEvaluator()
    # 2023-09 LPR=3.45%, 4倍=13.8%; 约定15% + 变相服务费24% = 39%
    res = evaluator.evaluate(
        contract_rate=0.15,
        principal=100000.0,
        contract_date="2023-09-01",
        disguised_fees_rate=0.24,
    )
    assert res.lpr_benchmark == 0.0345
    assert res.lpr_effective_date == "2023-08-21"
    assert res.ceiling_rate == 0.138
    assert res.effective_rate == 0.39
    assert res.is_usurious is True
    assert "穿透综合年化资金成本 39.0%" in (res.clamping_notice or "")
    assert res.enforceable_annual_interest == 13800.0


def test_limitation_calculator_article_718_fix():
    calc = LimitationCalculator()
    res = calc.evaluate(
        due_date="2023-01-01",
        demand_dates=["2023-03-01"],
        filing_date="2024-01-01",
        cause_of_action="房屋租赁合同纠纷",
    )
    assert res.is_expired is True
    assert res.is_peremptory is True
    assert "第七百一十八条" in (res.law_ref or "")


def test_legal_logic_gate_uses_real_date_limitation_and_lpr():
    gate = LegalLogicGate()
    ev_iou = EvidenceItem(evidence_id="EVD-1", title="借条原件", evidence_type="书证", content_summary="借款")
    ev_pay = EvidenceItem(evidence_id="EVD-2", title="银行转账回单", evidence_type="电子数据", content_summary="转账")

    # 1. 无“逾期3年”字面关键词，仅靠具体到期日与起诉日应触发真实时效测算拦截
    expired_state = {
        "metadata": {
            "cause": "民间借贷纠纷",
            "user_question": "2020年1月10日借款10万元，约定2021年1月10日到期，2025年6月1日向法院起诉要求还款。",
        },
        "case_facts": [],
        "evidence_items": [ev_iou, ev_pay],
    }
    res_exp = gate.evaluate(expired_state)
    assert res_exp.passed is False
    assert res_exp.error_code == "ERR_LIMITATION_EXPIRED"

    # 2. 中间存在明确催告日期，时效中断放行
    interrupted_state = {
        "metadata": {
            "cause": "民间借贷纠纷",
            "user_question": "2020年1月10日借款10万元，2021年1月10日到期，2023年5月1日曾书面催告还款，2025年6月1日向法院起诉。",
        },
        "case_facts": [],
        "evidence_items": [ev_iou, ev_pay],
    }
    res_ok = gate.evaluate(interrupted_state)
    assert res_ok.passed is True

    # 3. 2023年9月借款，年利率15% + 每月服务费2%(年化24%) 穿透超限拦截
    usury_state = {
        "metadata": {
            "cause": "民间借贷纠纷",
            "user_question": "2023年9月1日签订借款合同借款10万元，约定年利率15%，另按每月服务费2%收取，2024年3月1日到期，2024年6月1日向法院起诉。",
        },
        "case_facts": [],
        "evidence_items": [ev_iou, ev_pay],
    }
    res_usury = gate.evaluate(usury_state)
    assert res_usury.passed is False
    assert res_usury.error_code == "ERR_USURY_EXCEEDS_CEILING"

    metrics = extract_case_metrics(usury_state["metadata"]["user_question"])
    assert metrics["contract_date"] == "2023-09-01"
    assert metrics["disguised_fee_rate_pct"] == 24.0


def test_estoppel_detector_expanded_rules():
    detector = EstoppelDetector()
    res_void = detector.evaluate(["请求确认合同无效并支付违约金"])
    assert res_void.has_contradiction and res_void.conflict_type == "合同无效与违约金互斥"

    res_rescind = detector.evaluate(["请求解除合同同时要求被告继续履行交货"])
    assert res_rescind.has_contradiction and res_rescind.conflict_type == "继续履行与解除合同互斥"

    res_deposit = detector.evaluate(["要求双倍返还定金并同时支付违约金5万元"])
    assert res_deposit.has_contradiction and res_deposit.conflict_type == "定金罚则与违约金并用冲突"

    res_alt = detector.evaluate(["请求双倍返还定金或支付违约金二选一主张"])
    assert res_alt.has_contradiction is False


def test_precedent_registry_returns_empty_for_unknown_cause():
    matched = precedent_registry.match_precedents("股权转让纠纷", "股东回购对赌协议纠纷", top_k=2)
    assert matched == []


@pytest.mark.asyncio
async def test_law_grounding_rag_merge_and_citation_audit(monkeypatch):
    monkeypatch.setenv("LEGAL_ENABLE_LAW_RAG", "1")
    fake_rag_output = (
        "【法规库检索报告 - 「民间借贷纠纷」 Top 1 条命中】\n"
        "1. [CITE:law_1234abcd] [来源: 法律/中华人民共和国民法典.pdf | 第120页] | [哈希: aabbccddeeff]\n"
        "   条文: 《中华人民共和国民法典》第六百七十九条 自然人之间的借款合同，自贷款人提供借款时成立。\n"
    )
    with patch("domains.hsa.skills.federated.law_rag_tools.query_law_database") as mock_tool:
        mock_tool.ainvoke = AsyncMock(return_value=fake_rag_output)
        ctx, ledger = await retrieve_grounded_statutes("民间借贷纠纷", "自然人借款合意与交付")

    assert "[CITE:law_1234abcd]" in ctx
    assert any(item["citation_id"] == "law_1234abcd" for item in ledger)

    draft = "依据 [CITE:law_1234abcd] 认定借贷关系成立，另参考 [CITE:law_deadbeef] 予以支持。"
    audited, audit_res = audit_and_append_citations(draft, ledger)
    assert "law_1234abcd" in audit_res.verified_ids
    assert "law_deadbeef" in audit_res.unverified_ids
    assert audit_res.has_unverified is True
    assert "法源引文核验告警" in audited
    assert "法源引文溯源账本" in audited
    assert "合规边界提示" in audited


@pytest.mark.asyncio
async def test_multi_focus_dialectic_node_debates_multiple_foci():
    f1 = DisputeFocus(
        focus_id="FOCUS-01",
        issue_statement="借贷合意是否成立",
        cause_of_action="民间借贷纠纷",
        adjudication_tendency="待查",
    )
    f2 = DisputeFocus(
        focus_id="FOCUS-02",
        issue_statement="利息是否超过4倍LPR",
        cause_of_action="民间借贷纠纷",
        adjudication_tendency="超出部分不支持",
    )
    state = {
        "metadata": {"user_question": "借条约定年利率24%", "cause": "民间借贷纠纷"},
        "dispute_foci": [f1, f2],
        "active_focus_id": "FOCUS-02",
        "evidence_items": [],
        "dialectic_history": [],
    }
    with patch("domains.legal.agents.llm_client.ainvoke_legal_json", new=AsyncMock(return_value=(None, {"degraded": True, "degrade_reason": "mock"}))):
        out = await dialectic_node(state)  # type: ignore[arg-type]

    turns = out["dialectic_history"]
    assert len(turns) == 2
    assert turns[0].target_focus_id == "FOCUS-02"
    assert turns[1].target_focus_id == "FOCUS-01"


@pytest.mark.asyncio
async def test_coordinator_cause_safety_checkpointer_and_degraded_notice():
    saver = MemorySaver()
    coord = LegalStreamCoordinator()
    coord.bind_checkpointer(saver)
    assert coord._checkpointer is saver
    assert coord._detect_cause("股东对赌回购协议产生股权转让争议") == "民商事综合纠纷"
    assert coord._detect_cause("持借条要求归还借款10万元") == "民间借贷纠纷"

    with (
        patch("domains.legal.api.legal_stream_coordinator.contract_reviewer.areview", new=AsyncMock(return_value=("审查正文", {"prompt": 0, "completion": 0, "degraded": True, "degrade_reason": "timeout_35.0s"}))),
        patch("domains.legal.api.legal_stream_coordinator.history_manager.save_turn"),
    ):
        chunks = [
            c
            async for c in coord.coordinate_legal_stream(
                session_id="legal-degraded-1",
                message="【模式：合同审查】甲方拟与乙方签署合作协议",
            )
        ]
    joined = "".join(chunks)
    assert "推理引擎提示" in joined
    assert "确定性法律规则引擎" in joined
