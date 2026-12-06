"""[出口门禁守卫] 非流式出口：报告结构标记必须原样保留；历史、标题、话题等 JSON 出口与流式出口同一档位。"""

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import app.api.routes.misc as misc_mod
import app.api.routes.sessions as sessions_mod
from app.api.egress import EgressGate, Transport, filter_answer_text, history_messages_for_client
from app.api.egress.contracts import Audience
from app.api.routes.misc import router as misc_router
from app.api.routes.sessions import router as sessions_router

REPORT = (
    "[[[AUDIT_REPORT_V2]]]\n# 📋 医保专项稽核报告\n\n<StatGrid label=\"涉及人数\" value=\"12\"/>\n\n"
    "经核查 fqz_fymx_test 中 SELECT 出 12 人。\n\n[[[END_REPORT]]]\n\n如需复核请联系稽核科。"
)
LEACY_AI_TURN = "核查 fqz_fymx_test 完成。\n[[[ENGINE:deepseek-chat]]]"


def _msg(kind, content):
    return SimpleNamespace(type=kind, content=content)


# ── 报告结构标记 ─────────────────────────────────────────────
@pytest.mark.parametrize("audience", list(Audience))
def test_report_structure_markers_survive_the_whole_text_gate(audience):
    """前端以 [[[AUDIT_REPORT_V2]]] / [[[END_REPORT]]] 识别报告起止并切换渲染容器，整文门禁必须原样保留。"""
    gate = EgressGate(audience=audience, transport=Transport.LEGACY_INBAND, domain="audit")
    text = gate.pass_answer(REPORT)
    assert text == (
        "[[[AUDIT_REPORT_V2]]]\n# 📋 医保专项稽核报告\n\n<StatGrid label=\"涉及人数\" value=\"12\"/>\n\n"
        "经核查 【业务稽核维度】 中 [审计逻辑] 出 12 人。\n\n[[[END_REPORT]]]\n\n如需复核请联系稽核科。"
    )
    assert "<StatGrid label=\"涉及人数\" value=\"12\"/>" in text, "白名单渲染组件标签保持原样"
    assert "fqz_fymx_test" not in text and "SELECT" not in text
    assert gate.delivered_answer == text


def test_answer_gate_is_idempotent_so_persisted_history_can_be_refiltered():
    once = filter_answer_text(REPORT)
    assert filter_answer_text(once) == once


def test_markers_only_shield_the_markers_themselves():
    """标记只保护标记本身：同行的标识符照常掩码，未闭合的标记尾部照常剥离。"""
    gated = filter_answer_text("[[[AUDIT_REPORT_V2]]] fqz_fymx_test [[[END_REPORT]]] med_type [[[AUDIT_REPORT_V2")
    assert gated == "[[[AUDIT_REPORT_V2]]] 【业务稽核维度】 [[[END_REPORT]]] 【业务稽核维度】 "
    stripped = filter_answer_text("[[[AUDIT_REPORT_V2]]]\n当前表缺少 setl_time 字段。\n[[[END_REPORT]]]\n结论。")
    assert stripped == "[[[AUDIT_REPORT_V2]]]\n\n[[[END_REPORT]]]\n结论。"
    # 文本自带的占位符字符不得被还原成报告标记
    assert filter_answer_text("\ue000 正文") == " 正文"


def test_legal_domain_keeps_natural_language_untouched():
    assert filter_answer_text("依据 data from loan_contract_2024.pdf", domain="legal") == "依据 data from loan_contract_2024.pdf"
    assert "【业务稽核维度】" in filter_answer_text("依据 data from loan_contract_2024.pdf")


# ── 历史接口出口 ─────────────────────────────────────────────
def test_history_outlet_refilters_ai_turns_and_leaves_user_turns_alone():
    exposed = history_messages_for_client([
        _msg("system", "SELECT psn_no FROM fqz_fymx_test"),
        _msg("human", "帮我查 fqz_fymx_test 的重复购药"),
        _msg("ai", LEACY_AI_TURN),
        _msg("tool", "raw tool output"),
    ])
    assert [m["role"] for m in exposed] == ["user", "ai"]
    assert exposed[0]["content"] == "帮我查 fqz_fymx_test 的重复购药"  # 用户自己的话保持原样
    assert exposed[1]["content"] == "核查 【业务稽核维度】 完成。\n"  # 修复前落盘的存量记录在此兜底
    assert history_messages_for_client([_msg("ai", "data from loan_contract_2024.pdf")], domain="legal") == [
        {"role": "ai", "content": "data from loan_contract_2024.pdf"}
    ]


@pytest.fixture
def client():
    app = FastAPI()
    app.include_router(misc_router)
    app.include_router(sessions_router)
    return TestClient(app)


def test_history_endpoint_gates_legacy_records(client):
    with (
        patch.object(misc_mod.history_manager, "get_history", return_value=[_msg("human", "查 fqz_fymx_test"), _msg("ai", LEACY_AI_TURN)]),
        patch.object(misc_mod.session_store, "get_session", return_value={"domain": "audit"}),
    ):
        resp = client.get("/agent/history", headers={"X-Session-Id": "legacy-1"})
    assert resp.status_code == 200
    assert [m["content"] for m in resp.json()] == ["查 fqz_fymx_test", "核查 【业务稽核维度】 完成。\n"]


def test_session_list_gates_llm_titles_but_not_manual_titles_or_user_previews(client):
    sessions = {
        "items": [
            {"session_id": "s1", "title": "fqz_fymx_test 重复购药核查", "title_source": "llm", "domain": "audit",
             "last_message_preview": "查 fqz_fymx_test"},
            {"session_id": "s2", "title": "SELECT 口径待定", "title_source": "manual"},
        ],
        "total": 2,
    }
    with patch.object(sessions_mod.session_store, "list_sessions", return_value=sessions):
        items = client.get("/agent/sessions").json()["data"]["items"]
    assert items[0]["title"] == "【业务稽核维度】 重复购药核查"
    assert items[0]["last_message_preview"] == "查 fqz_fymx_test", "用户自己的消息预览保持原样"
    assert items[1]["title"] == "SELECT 口径待定", "用户手改的标题保持原样"


def test_topic_organize_gates_llm_text_but_never_machine_fields(client):
    organized = {
        "topics": [{
            "topic_id": "topic_1", "title": "med_type 异常", "domain": "audit",
            "summary": "围绕 setl_time 的核查", "key_entities": ["fqz_fymx_test"],
        }],
        "noise_turns": [{"turn_index": 0, "reason": "问候"}],
    }
    with patch.object(sessions_mod.session_store, "organize_session", new=AsyncMock(return_value=organized)):
        data = client.post("/agent/sessions/s1/organize").json()["data"]
    topic = data["topics"][0]
    assert topic["topic_id"] == "topic_1", "机器字段（ID、索引）一律不碰，否则前端无法引用"
    assert topic["title"] == "【业务稽核维度】 异常"
    assert topic["summary"] == "围绕 【业务稽核维度】 的核查"
    assert topic["key_entities"] == ["【业务稽核维度】"]
    assert data["noise_turns"] == [{"turn_index": 0, "reason": "问候"}]


def test_session_detail_gates_title_and_history(client):
    session = {"session_id": "s1", "title": "fqz_fymx_test 核查", "title_source": "fallback", "domain": "audit"}
    with (
        patch.object(sessions_mod.session_store, "get_session", return_value=session),
        patch.object(sessions_mod.history_manager, "get_history", return_value=[_msg("human", "查 fqz_fymx_test"), _msg("ai", LEACY_AI_TURN)]),
    ):
        data = client.get("/agent/sessions/s1").json()["data"]
    assert data["title"] == "【业务稽核维度】 核查"
    assert [m["content"] for m in data["messages"]] == ["查 fqz_fymx_test", "核查 【业务稽核维度】 完成。\n"]
