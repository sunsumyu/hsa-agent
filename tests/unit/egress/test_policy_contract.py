"""[出口门禁守卫] 策略单一事实源的完整性：新增级别、事件、标签、节点必须显式登记。"""

from app.api.egress.contracts import Audience, ContentClass
from app.api.egress.policy import (
    DELIVERABLE_NODES,
    EGRESS_POLICY,
    EVENT_ALLOWED_CLASSES,
    LEGACY_CONTAINER_CLASS,
    LEGACY_TAG_CLASS,
    answer_profile_for,
    legacy_frame_class,
)
from app.api.events.sse_contract import SSEEventType


def test_every_audience_has_an_explicit_policy():
    assert set(EGRESS_POLICY) == set(Audience)
    for allowed in EGRESS_POLICY.values():
        assert allowed, "每个受众都必须有非空的显式策略"


def test_end_user_allowlist_is_pinned():
    """普通用户只允许：交付正文、阶段状态、会话标题、流控信令。扩大此集合必须改这条断言。"""
    assert EGRESS_POLICY[Audience.END_USER] == {
        ContentClass.ANSWER,
        ContentClass.PROGRESS,
        ContentClass.TITLE,
        ContentClass.CONTROL,
    }


def test_internal_classes_are_never_allowed_for_end_user():
    internal = {
        ContentClass.REASONING,
        ContentClass.NODE_INTERMEDIATE,
        ContentClass.TOOL_IO,
        ContentClass.TELEMETRY,
        ContentClass.DIAGNOSTIC,
    }
    assert not (internal & EGRESS_POLICY[Audience.END_USER])


def test_every_sse_event_type_is_registered_exactly_once():
    assert set(EVENT_ALLOWED_CLASSES) == set(SSEEventType), "新增 SSE 事件类型必须先定级"
    for classes in EVENT_ALLOWED_CLASSES.values():
        assert classes and classes <= set(ContentClass)


def test_status_cannot_carry_reasoning_and_message_cannot_carry_tool_io():
    """防止给思维链贴「阶段状态」标签绕过策略。

    MESSAGE 额外允许 DIAGNOSTIC：带内文本流里管理员专属的说明性文本只能走文本通道，
    而 DIAGNOSTIC 对普通用户始终不可见（见 test_internal_classes_are_never_allowed_for_end_user）。
    """
    assert EVENT_ALLOWED_CLASSES[SSEEventType.STATUS] == {ContentClass.PROGRESS}
    assert EVENT_ALLOWED_CLASSES[SSEEventType.MESSAGE] == {ContentClass.ANSWER, ContentClass.DIAGNOSTIC}
    assert EVENT_ALLOWED_CLASSES[SSEEventType.THOUGHT] == {ContentClass.REASONING, ContentClass.NODE_INTERMEDIATE}


def test_legacy_frames_are_classified_and_unknown_frames_default_to_internal():
    assert set(LEGACY_TAG_CLASS) == {"STATUS", "MOVE", "SCHEMA", "LOGIC", "SQL", "BOOKSHELF", "THOUGHT", "RESOURCE", "ENGINE", "VERSION"}
    assert LEGACY_TAG_CLASS["STATUS"] is ContentClass.PROGRESS
    for internal_tag in ("MOVE", "SCHEMA", "LOGIC", "SQL", "BOOKSHELF", "THOUGHT"):
        assert LEGACY_TAG_CLASS[internal_tag] is ContentClass.TOOL_IO
    assert set(LEGACY_CONTAINER_CLASS) == {":::sql_trace"}

    assert legacy_frame_class("[[[STATUS:正在核查...]]]") is ContentClass.PROGRESS
    assert legacy_frame_class("[[[SCHEMA:default.fqz_fymx_test:psn_no]]]") is ContentClass.TOOL_IO
    assert legacy_frame_class(":::sql_trace SELECT 1") is ContentClass.TOOL_IO
    # 未登记的帧一律按内部内容处理
    assert legacy_frame_class("[[[SOMETHING_NEW:x]]]") is ContentClass.TOOL_IO
    assert legacy_frame_class(":::brand_new_container") is ContentClass.TOOL_IO
    assert legacy_frame_class("plain text") is ContentClass.TOOL_IO
    assert legacy_frame_class("") is ContentClass.TOOL_IO


def test_only_registered_nodes_produce_deliverable_answer():
    assert DELIVERABLE_NODES == frozenset({"REPORTER"})


def test_unknown_domain_gets_the_strictest_answer_profile():
    strict = answer_profile_for("audit")
    assert answer_profile_for(None) is strict
    assert answer_profile_for("some-new-domain") is strict
    legal = answer_profile_for("legal")
    assert not legal.mask_sql_keywords and not legal.mask_identifiers
