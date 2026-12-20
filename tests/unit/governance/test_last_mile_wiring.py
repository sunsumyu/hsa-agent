"""End-to-end unit tests for the 3 last-mile Copilot Fusion & anti-poisoning closures:
1. HTTP `/agent/chat` `effort_level` passthrough via `effort_level_context` -> `LLMProvider` & `ModelPoolRouter`.
2. `workflow_pattern: single_model | cascade` wiring in `route_sqlexec_post` & `judge_semantic_alignment`.
3. Write + Read anti-poisoning SQL linter enforcement across `consolidation_guard`, `ActionCache`, `ExperienceManager`, and `SemanticMemory`.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
from langchain_core.documents import Document
from langchain_core.messages import AIMessage, HumanMessage

from app.api.routes import chat as chat_route_mod
from app.core.context.context import effort_level_context
from app.core.guardrails import semantic_alignment_judge as judge_mod
from app.core.llm_provider import LLMProvider
from app.core.memory.action_cache import ActionCacheManager
from app.core.memory.consolidation_guard import (
    is_experience_text_compliant,
    is_sql_safe_for_consolidation,
    validate_sql_for_consolidation,
)
from app.core.memory.experience import ExperienceManager
from app.core.memory.semantic_memory import SemanticMemory
from app.infra.model_pool_router import ModelPoolRouter
from domains.hsa.orchestration.graph_route_coordinator import route_sqlexec_post


def test_chat_endpoint_binds_effort_level_context_and_rejects_invalid(monkeypatch):
    captured = {}

    async def _fake_coordinate_stream(**kwargs):
        provider = LLMProvider.__new__(LLMProvider)
        rc = provider._build_routing_config(None, kwargs["session_id"], [SimpleNamespace(content=kwargs["message"])])
        captured["effort_in_stream"] = effort_level_context.get()
        captured["routing_effort"] = rc["configurable"].get("effort_level")
        captured["workflow_judge"] = ModelPoolRouter().resolve_workflow_pattern("judge")
        yield "ok"

    monkeypatch.setattr(chat_route_mod.chat_stream_coordinator, "coordinate_stream", _fake_coordinate_stream)

    app = FastAPI()
    app.include_router(chat_route_mod.router)
    client = TestClient(app)

    resp = client.post("/agent/chat", json={"message": "查一下总人数", "effort_level": "standard", "session_id": "s-eff"})
    assert resp.status_code == 200
    assert resp.headers.get("X-Effort-Level") == "standard"
    assert captured["effort_in_stream"] == "standard"
    assert captured["routing_effort"] == "standard"
    assert captured["workflow_judge"] == "single_model"
    # ContextVar must be reset after stream completes
    assert effort_level_context.get() is None

    bad_resp = client.post("/agent/chat", json={"message": "查一下总人数", "effort_level": "turbo_invalid"})
    assert bad_resp.status_code == 422


def test_workflow_pattern_skips_soft_critic_and_stage3_llm_judge_but_keeps_hard_gates(monkeypatch):
    from domains.hsa.orchestration import graph_route_coordinator as grc_mod

    monkeypatch.setattr(grc_mod.QualityGate, "should_trigger_human_approval", staticmethod(lambda s: False))
    monkeypatch.setattr(grc_mod.QualityGate, "should_trigger_critic", staticmethod(lambda s: True))

    soft_state = {
        "current_turn_query": "查一下总数",
        "messages": [HumanMessage(content="查一下总数"), AIMessage(content="共10条")],
        "retry_count": 0,
    }
    # Under default ('high' -> cascade), speculative soft CRITIC triggers
    assert route_sqlexec_post(soft_state) == "CRITIC"

    # Under 'standard' (-> single_model), speculative soft CRITIC is skipped,
    # while hard error_log STILL routes to CRITIC self-heal!
    tok = effort_level_context.set("standard")
    try:
        assert route_sqlexec_post(soft_state) == "CONSOLIDATOR"
        hard_err_state = {**soft_state, "error_log": "SQL syntax error"}
        assert route_sqlexec_post(hard_err_state) == "CRITIC"

        # Stage 1 deterministic HARD_EVIDENCE_CLAIMS still blocks in single_model
        ok_hard, msg_hard = judge_mod.judge_semantic_alignment("SELECT count(*) FROM t", "发现单价一致违规")
        assert ok_hard is False
        assert "硬规则" in msg_hard

        # Stage 3 LLM judge is skipped in single_model (would fail if llm_provider.chat were called)
        def _boom(*args, **kwargs):
            raise AssertionError("Stage 3 LLM judge should not be called in single_model mode")

        monkeypatch.setattr(judge_mod.llm_provider, "chat", _boom)
        ok_soft, _ = judge_mod.judge_semantic_alignment("SELECT count(*) FROM t", "建议相关科室加强自查整改")
        assert ok_soft is True
    finally:
        effort_level_context.reset(tok)


def test_anti_poisoning_filters_split_like_on_write_and_read(tmp_path: Path, monkeypatch):
    from app.core.bootstrap import register_services

    register_services()
    bad_sql = (
        "SELECT count(*) FROM fqz_fymx_test "
        "WHERE TRIM(fixmedins_name) LIKE '%妇幼保健院%' AND TRIM(fixmedins_name) LIKE '%铜仁%'"
    )
    good_sql = "SELECT count(*) FROM fqz_fymx_test WHERE TRIM(fixmedins_name) LIKE '%铜仁市妇幼保健院%'"

    ok_bad, reason = validate_sql_for_consolidation(bad_sql)
    assert ok_bad is False
    assert reason and "SQL_LINTER_REJECTED" in reason
    assert is_sql_safe_for_consolidation(good_sql) is True
    assert is_experience_text_compliant(f"参考SQL:\n```sql\n{bad_sql}\n```") is False
    assert is_experience_text_compliant(f"参考SQL:\n```sql\n{good_sql}\n```") is True

    # 1. ActionCache read-side eviction of pre-existing poisoned L0 entry
    ac = ActionCacheManager(cache_file=str(tmp_path / "ac.json"))
    monkeypatch.setattr(ActionCacheManager, "engine", property(lambda self: None))
    q = "核查铜仁市妇幼保健院明细总数"
    poisoned_item = {"question": q, "sql": bad_sql, "tenant_id": "default"}
    ac.cache = [poisoned_item]
    ac.lookup = {q: poisoned_item}
    assert ac.search(q, tenant_id="default") is None
    assert q not in ac.lookup

    # 2. ExperienceManager read-side skip of poisoned golden_sql, falling through to clean runner-up
    exp_mgr = ExperienceManager()
    fake_vs = SimpleNamespace(
        similarity_search=lambda query, k=3: [
            Document(page_content="bad", metadata={"intent": "bad", "golden_sql": bad_sql}),
            Document(page_content="good", metadata={"intent": "good", "golden_sql": good_sql}),
        ]
    )
    monkeypatch.setattr(exp_mgr, "_get_vector_store", lambda: fake_vs)
    monkeypatch.setattr(exp_mgr, "_record_hits", lambda intents: None)
    recalled = exp_mgr.get_relevant_experience([q], k=1)
    assert "铜仁市妇幼保健院" in recalled
    assert "AND TRIM(fixmedins_name) LIKE '%铜仁%'" not in recalled

    # 3. SemanticMemory read-side eviction of poisoned Redis L1 cache
    deleted_keys = []
    fake_redis = SimpleNamespace(
        get_cache=lambda key: f"```sql\n{bad_sql}\n```",
        set_cache=lambda *a, **kw: None,
        client=SimpleNamespace(delete=lambda k: deleted_keys.append(k)),
    )
    monkeypatch.setattr("app.core.memory.semantic_memory.redis_manager", fake_redis)
    fake_adapter = SimpleNamespace(
        search_with_score=lambda path, emb, query, k=4: [
            (Document(page_content=f"```sql\n{good_sql}\n```", metadata={}), 0.1)
        ]
    )
    sem = SemanticMemory(str(tmp_path / "sem"), embeddings=SimpleNamespace(), adapter=fake_adapter)
    docs = sem.recall_expert_knowledge(q, k=1)
    assert len(docs) == 1
    assert good_sql in docs[0].page_content
    assert any("exp_query:" in k for k in deleted_keys)


def test_reflection_agent_fast_forwards_deterministic_ast_linter_and_strips_tool_call(monkeypatch):
    import asyncio
    from domains.hsa.agents.reflection_agent import AuditReflectionAgent

    agent = AuditReflectionAgent(max_retries=3)

    # 1. Deterministic AST linter message bypasses Critic LLM in 0ms without erasing error
    def _should_not_call_llm(*args, **kwargs):
        raise AssertionError("Critic LLM must not be called for deterministic AST linter feedback")

    monkeypatch.setattr("app.core.llm_provider.llm_provider.chat", _should_not_call_llm)
    ast_err = "【SQL 逻辑审查拦截】❌ [语义拦截] 禁止将单一实体名拆分为同列 `fixmedins_name` 多条模糊条件"
    patch = asyncio.run(agent.reflect({"retry_count": 0, "error_log": ast_err}, config={}))
    assert ast_err in patch["error_log"]
    assert patch["retry_count"] == 1

    # 2. Non-linter error calls Critic LLM, strips leaked <tool_call> XML, and preserves original_error
    async def _leaked_tool_call(*args, **kwargs):
        return AIMessage(content="请修正列名。\n<tool_call><function=execute_audit_sql>SELECT bad</tool_call>")

    monkeypatch.setattr("app.core.llm_provider.llm_provider.chat", _leaked_tool_call)
    patch2 = asyncio.run(agent.reflect({"retry_count": 0, "error_log": "Unknown column foo"}, config={}))
    assert "<tool_call>" not in patch2["error_log"]
    assert "Unknown column foo" in patch2["error_log"]
    assert "请修正列名" in patch2["error_log"]


def test_semantic_memory_similarity_floor_versioned_key_and_write_guard(monkeypatch, tmp_path):
    from langchain_core.documents import Document
    from app.core.memory.semantic_memory import EXPERIENCE_CACHE_VERSION, SemanticMemory

    cached_writes = []
    added_docs = []
    fake_redis = SimpleNamespace(
        get_cache=lambda key: None,
        set_cache=lambda key, value, **kw: cached_writes.append((key, value)),
        client=SimpleNamespace(delete=lambda k: None),
    )
    monkeypatch.setattr("app.core.memory.semantic_memory.redis_manager", fake_redis)

    # 1. Low-similarity unrelated doc (e.g. 铜仁 -> 哲觉, raw L2=1.8 => sim=0.357 < 0.45) is dropped & not cached
    unrelated_adapter = SimpleNamespace(
        search_with_score=lambda path, emb, query, k=4: [
            (Document(page_content="哲觉镇中心卫生院可用 LIKE '%哲觉%' 查询", metadata={}), 1.8)
        ],
        add_document=lambda path, emb, doc: (added_docs.append(doc), True)[1],
    )
    sem = SemanticMemory(str(tmp_path / "sem_floor"), embeddings=SimpleNamespace(), adapter=unrelated_adapter)
    docs = sem.recall_expert_knowledge("统计铜仁市妇幼保健院总费用", k=1)
    assert docs == []
    assert cached_writes == []

    # 2. High-similarity compliant doc caches under versioned Redis key
    relevant_adapter = SimpleNamespace(
        search_with_score=lambda path, emb, query, k=4: [
            (Document(page_content="铜仁市妇幼保健院使用精确等值过滤", metadata={}), 0.2)
        ],
        add_document=lambda path, emb, doc: (added_docs.append(doc), True)[1],
    )
    sem_ok = SemanticMemory(str(tmp_path / "sem_ok"), embeddings=SimpleNamespace(), adapter=relevant_adapter)
    docs_ok = sem_ok.recall_expert_knowledge("统计铜仁市妇幼保健院总费用", k=1)
    assert len(docs_ok) == 1
    assert cached_writes[0][0] == f"exp_query:{EXPERIENCE_CACHE_VERSION}:统计铜仁市妇幼保健院总费用"

    # 3. Write-side guard blocks non-compliant split-LIKE SQL from entering vector store or Redis
    bad_sql = (
        "SELECT count() FROM fqz_gz_jzsj_all_ql "
        "WHERE TRIM(fixmedins_name) LIKE '%妇幼保健院%' AND TRIM(fixmedins_name) LIKE '%铜仁%'"
    )
    assert sem_ok.learn_experience("bad_topic", f"```sql\n{bad_sql}\n```") is False
    assert added_docs == []
    assert all("bad_topic" not in k for k, _ in cached_writes)
