"""Unit tests for user/tenant scope filtering in MemoryHub recall."""

import pytest

from app.core.memory.base import MemoryItem
from app.core.memory.manager import MemoryHub


@pytest.mark.unit
def test_filter_by_scope_isolates_user_memories():
    items = [
        MemoryItem(content="租户规范", memory_type="semantic", metadata={"scope": "tenant"}),
        MemoryItem(content="全局规范", memory_type="semantic", metadata={"scope": "global"}),
        MemoryItem(content="无scope旧数据", memory_type="semantic", metadata={}),
        MemoryItem(content="张三个人偏好", memory_type="semantic", metadata={"scope": "user", "user_id": "u_alice"}),
        MemoryItem(content="李四个人偏好", memory_type="semantic", metadata={"scope": "user", "user_id": "u_bob"}),
        MemoryItem(content="无主user记忆", memory_type="semantic", metadata={"scope": "user"}),
    ]

    alice_visible = MemoryHub._filter_by_scope(items, user_id="u_alice")
    assert [i.content for i in alice_visible] == [
        "租户规范",
        "全局规范",
        "无scope旧数据",
        "张三个人偏好",
    ]

    anon_visible = MemoryHub._filter_by_scope(items, user_id=None)
    assert [i.content for i in anon_visible] == [
        "租户规范",
        "全局规范",
        "无scope旧数据",
    ]
