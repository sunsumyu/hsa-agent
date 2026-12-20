"""
tests/unit/memory/test_consolidation_hardening.py
=================================================
Regression unit tests covering all 7 consolidation & recall pipeline fixes:
1. ActionCache L2 vector search skips null/malformed embeddings safely
2. ActionCache & ExperienceManager block DDL/DML, logical contradictions, and fqz_temp_* tables
3. ActionCache capacity cap evicts coldest entries from all lookup indexes
4. ExperienceManager records real wall-clock timestamps and writes pool.json atomically via os.replace
5. SchemaRegistry exposes deterministic dynamic schema_hash that updates on config reload
6. Consolidator enforces sql_validated != False, dynamic schema_hash, and SQL reuse guardrails
7. PlannerEvaluator evicts stale schema_hash or unsafe cached SQL while preserving legacy compatibility
8. EpisodicMemory.format_experience_for_prompt retains task breakdown steps
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from domains.hsa.agents.consolidator_agent import AuditConsolidatorAgent, extract_consolidation_payload
from domains.hsa.agents.planner_evaluator import evaluate_action_cache
from app.core.memory.action_cache import ActionCacheManager
from app.core.memory.base import MemoryItem
from app.core.memory.consolidation_guard import is_sql_safe_for_consolidation, validate_sql_for_consolidation
from app.core.memory.experience import ExperienceManager
from app.core.memory.types.episodic import EpisodicMemory
from app.core.registry.schema_registry import SchemaRegistry


def test_consolidation_guard_blocks_ddl_temp_tables_and_contradictions():
    ok, _ = validate_sql_for_consolidation("SELECT psn_no, sum(medfee_sumamt) FROM fqz_gz_jzsj_all_ql GROUP BY psn_no")
    assert ok is True
    assert is_sql_safe_for_consolidation("SELECT 1") is True

    for bad_sql, expected_prefix in [
        ("", "EMPTY_SQL"),
        ("SELECT * FROM fqz_gz_jzsj_all_ql JOIN fqz_temp_sl_abc123 ON psn_no = id", "EPHEMERAL_TEMP_TABLE"),
        ("DROP TABLE fqz_gz_jzsj_all_ql", "AST_SECURITY_REJECTED"),
        ("SELECT 1; DELETE FROM fqz_gz_jzsj_all_ql", "AST_SECURITY_REJECTED"),
        ("SELECT * FROM fqz_fymx_test WHERE gend NOT LIKE '1%' AND gend NOT LIKE '2%'", "LOGICAL_CONTRADICTION"),
    ]:
        safe, reason = validate_sql_for_consolidation(bad_sql)
        assert safe is False
        assert str(reason).startswith(expected_prefix)


def test_action_cache_search_handles_null_embeddings_and_save_blocks_unsafe_sql(tmp_path):
    cache_path = tmp_path / "action_cache.json"
    seed_rows = [
        {
            "question": "旧版本无向量条目",
            "sql": "SELECT count(*) FROM fqz_fymx_test",
            "embedding": None,
            "hit_count": 0,
        },
        {
            "question": "带向量匹配条目",
            "sql": "SELECT psn_no FROM fqz_fymx_test",
            "embedding": [1.0, 0.0, 0.0],
            "hit_count": 0,
        },
    ]
    cache_path.write_text(json.dumps(seed_rows, ensure_ascii=False), encoding="utf-8")

    mgr = ActionCacheManager(cache_file=str(cache_path))
    mgr._engine = SimpleNamespace(embed_query=lambda _: [1.0, 0.0, 0.0])

    fake_redis = MagicMock()
    fake_redis.get_cache.return_value = None
    with patch("app.core.memory.action_cache.redis_manager", fake_redis):
        hit = mgr.search("与第二个问题语义相同但文本不同", threshold=0.85)
        assert hit is not None
        assert hit["question"] == "带向量匹配条目"

        # Unsafe SQL rejected on save
        assert mgr.save("恶意问题", "DROP TABLE fqz_fymx_test") is False
        assert mgr.save("临时表问题", "SELECT * FROM fqz_temp_sl_999") is False
        assert mgr.save("矛盾问题", "SELECT * FROM fqz_fymx_test WHERE gend NOT LIKE '1%' AND gend NOT LIKE '2%'") is False

        # Safe save must not persist "embedding": None
        # engine 属性在 _engine 为 None 时会惰性加载真实引擎，这里用返回空向量的引擎模拟嵌入失败
        mgr._engine = SimpleNamespace(embed_query=lambda _: None)
        assert mgr.save("安全问题", "SELECT psn_no FROM fqz_fymx_test") is True

    persisted = json.loads(cache_path.read_text(encoding="utf-8"))
    saved_entry = next(e for e in persisted if e["question"] == "安全问题")
    assert "embedding" not in saved_entry


def test_action_cache_capacity_evicts_coldest_entries(tmp_path):
    cache_path = tmp_path / "cap_cache.json"
    mgr = ActionCacheManager(cache_file=str(cache_path), max_entries=3)

    fake_redis = MagicMock()
    fake_redis.get_cache.return_value = None
    with patch("app.core.memory.action_cache.redis_manager", fake_redis):
        mgr.save("热问题1", "SELECT 1")
        mgr.save("冷问题2", "SELECT 2")
        mgr.save("温问题3", "SELECT 3")
        # Boost hit counts of 1 and 3
        mgr.search("热问题1")
        mgr.search("热问题1")
        mgr.search("温问题3")
        # Trigger capacity eviction with 4th entry
        mgr.save("新问题4", "SELECT 4")

    assert len(mgr.cache) == 3
    assert "冷问题2" not in mgr.lookup
    assert mgr.normalize_question("冷问题2") not in mgr.canonical_lookup
    assert "热问题1" in mgr.lookup


def test_experience_manager_real_timestamp_atomic_write_and_guard(tmp_path, monkeypatch):
    pool_file = tmp_path / "pool.json"
    monkeypatch.setattr("app.core.memory.experience.POOL_FILE", str(pool_file))
    fake_adapter = MagicMock()
    fake_adapter.add_document.return_value = True
    mgr = ExperienceManager(vector_adapter=fake_adapter)

    assert mgr.save_audit_experience(["删表攻击"], "DROP TABLE fqz_fymx_test") is False
    assert mgr.save_audit_experience(["临时表关联"], "SELECT * FROM fqz_temp_sl_123") is False
    assert not pool_file.exists()

    replace_calls = []
    real_replace = os.replace

    def spy_replace(src, dst):
        replace_calls.append((src, dst))
        return real_replace(src, dst)

    monkeypatch.setattr("app.core.memory.experience.os.replace", spy_replace)
    before = time.time() - 1
    assert mgr.save_audit_experience(["正常核算任务"], "SELECT count(*) FROM fqz_fymx_test") is True
    assert len(replace_calls) == 1
    assert replace_calls[0][1] == str(pool_file)

    data = json.loads(pool_file.read_text(encoding="utf-8"))
    assert data[0]["ts"] >= before


def test_schema_registry_dynamic_schema_hash_changes_on_config_update(tmp_path):
    cfg = tmp_path / "schema_registry.yaml"
    cfg.write_text("db_engine: clickhouse\nmain_table: fqz_gz_jzsj_all_ql\ntables: []\n", encoding="utf-8")
    reg = SchemaRegistry(config_path=cfg)
    h1 = reg.get_schema_hash()
    assert len(h1) == 12
    assert h1 == reg.get_schema_hash()

    cfg.write_text(
        "db_engine: clickhouse\nmain_table: fqz_gz_jzsj_all_ql\ntables:\n  - name: fqz_new_tbl\n    fields: []\n",
        encoding="utf-8",
    )
    reg.reload()
    h2 = reg.get_schema_hash()
    assert len(h2) == 12
    assert h2 != h1


@pytest.mark.asyncio
async def test_consolidator_and_planner_evaluator_enforce_validation_and_schema_hash(tmp_path, monkeypatch):
    # 1. Explicit sql_validated=False rejected
    bad_payload = extract_consolidation_payload(
        {
            "tasks": ["核查"],
            "sql_query": "SELECT 1",
            "raw_data": "[{'c': 1}]",
            "sql_validated": False,
        }
    )
    assert bad_payload.is_successful is False

    # 2. Valid state persists dynamic schema_hash and rejects temp table from ActionCache/Experience
    cache_mgr = ActionCacheManager(cache_file=str(tmp_path / "ac.json"))
    exp_mgr = ExperienceManager(vector_adapter=MagicMock())
    monkeypatch.setattr("app.core.memory.experience.POOL_FILE", str(tmp_path / "pool.json"))
    monkeypatch.setattr("domains.hsa.agents.consolidator_agent.action_cache_manager", cache_mgr)
    monkeypatch.setattr("domains.hsa.agents.consolidator_agent.experience_manager", exp_mgr)
    monkeypatch.setattr("app.core.memory.semantic_memory.action_cache_manager", cache_mgr)

    mock_episodic = MagicMock(record_episode=AsyncMock())
    monkeypatch.setattr("app.core.memory.manager.memory_hub", MagicMock(episodic=mock_episodic))
    fake_redis = MagicMock()
    fake_redis.get_cache.return_value = None
    monkeypatch.setattr("app.core.memory.action_cache.redis_manager", fake_redis)
    monkeypatch.setattr("domains.hsa.agents.consolidator_agent.schema_registry.get_schema_hash", lambda: "hash_curr_01")
    monkeypatch.setattr("app.core.registry.schema_registry.schema_registry.get_schema_hash", lambda: "hash_curr_01")

    agent = AuditConsolidatorAgent()
    await agent.consolidate(
        {
            "current_turn_query": "临时表关联排查",
            "tasks": ["团伙分析"],
            "sql_query": "SELECT * FROM fqz_temp_sl_abc1",
            "raw_data": "[{'x': 1}]",
            "sql_validated": True,
        }
    )
    assert len(cache_mgr.cache) == 0

    await agent.consolidate(
        {
            "current_turn_query": "合规门诊排查",
            "tasks": ["门诊超量"],
            "sql_query": "SELECT psn_no FROM fqz_fymx_test",
            "raw_data": "[{'psn_no': 'P1'}]",
            "sql_validated": True,
        }
    )
    assert len(cache_mgr.cache) == 1
    assert cache_mgr.cache[0]["schema_hash"] == "hash_curr_01"

    # Current schema matches -> hit
    hit = evaluate_action_cache("合规门诊排查", target_prompt_ver="2.0")
    assert hit is not None and hit["cache_hit"] is True

    # Schema changed -> cache miss & evicted
    monkeypatch.setattr("app.core.registry.schema_registry.schema_registry.get_schema_hash", lambda: "hash_next_02")
    miss = evaluate_action_cache("合规门诊排查", target_prompt_ver="2.0")
    assert miss is None
    assert len(cache_mgr.cache) == 0


def test_episodic_format_includes_task_breakdown():
    mem = EpisodicMemory(storage=MagicMock())
    text = mem.format_experience_for_prompt(
        [
            MemoryItem(
                memory_type="episodic",
                content={
                    "question": "全面体检",
                    "methodology": "L2 多专家协同",
                    "tasks": ["性别用药排查", "负数退费核查", "大额离群"],
                    "success": True,
                },
            )
        ]
    )
    assert "拆解步骤:" in text
    assert "性别用药排查；负数退费核查；大额离群" in text
