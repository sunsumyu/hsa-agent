"""
tests/unit/agents/test_evidence_extractor_intent_deferral.py
==============================================================
红灯测试：统计基线/中间结果的「推迟采纳」闭环

Coder 的两阶段基线探测若第一阶段结果被当成最终证据，路由会立即锁定出图。本文件验证：
1. 证据提取器不采纳「答非所问」的结果集，并产出可回注的推迟状态；
2. 推迟后路由回到 SQLEXEC，Coder 收到定向提示；最终结果被采纳后正常锁定出图；
3. 推迟后始终拿不到证据时，报告必须按「核查未完成」收尾，而不是落入合规零发现模板。
"""

import json
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from domains.hsa.agents.coder_agent import AuditCoderAgent
from domains.hsa.agents.coder_prompt_assembler import assemble_coder_prompt
from domains.hsa.agents.fast_route_executor import _apply_zero_row_fallback
from app.core.guardrails.intent_coverage_guard import (
    EVIDENCE_DEFERRAL_KEY,
    INTENT_UNRESOLVED_KEY,
    MAX_INTENT_DEFERRALS_PER_TURN,
)
from app.core.state_governance import create_turn_reset_patch
from app.core.tool_engine.tool_evidence_extractor import tool_evidence_extractor
from domains.hsa.orchestration.graph_route_coordinator import route_sqlexec_post
from domains.hsa.reporting.conclusion_orchestrator import _detect_restricted_mode, resolve_conclusion

# 与 tests/unit/guardrails/test_intent_coverage_guard.py 同源：2026-12-05 线上真实 Case
BASELINE_SQL = (
    "WITH base AS (SELECT TRIM(psn_no) AS psn_no, TRIM(hilist_code) AS drug_code, "
    "any(TRIM(hilist_name)) AS drug_name, count(*) AS buy_cnt, "
    "countDistinct(TRIM(fixmedins_code)) AS org_cnt, sum(cnt) AS total_qty, "
    "sum(det_item_fee_sumamt) AS total_fee, min(setl_time) AS first_time, max(setl_time) AS last_time, "
    "dateDiff('day', min(setl_time), max(setl_time)) AS span_days "
    "FROM fqz_fymx_test WHERE TRIM(hilist_code) <> '' GROUP BY psn_no, drug_code) "
    "SELECT drug_code, any(drug_name) AS drug_name, count(*) AS psn_drug_pairs, "
    "quantile(0.95)(buy_cnt) AS p95_buy_cnt, quantile(0.95)(total_qty) AS p95_total_qty, "
    "quantile(0.95)(CASE WHEN span_days > 0 THEN total_qty / span_days ELSE total_qty END) AS p95_daily_qty "
    "FROM base GROUP BY drug_code HAVING psn_drug_pairs >= 5 ORDER BY psn_drug_pairs DESC LIMIT 50"
)
BASELINE_ROW = {
    "drug_code": "ZD01BAY0318010102251",
    "drug_name": "益母草颗粒",
    "psn_drug_pairs": 460,
    "p95_buy_cnt": 3.0,
    "p95_total_qty": 20.0,
    "p95_daily_qty": 20.0,
}
FINAL_SQL = "SELECT psn_no, buy_cnt, org_cnt, total_fee FROM base ORDER BY total_fee DESC LIMIT 10"
FINAL_ROWS = [{"psn_no": "P1", "buy_cnt": 12, "org_cnt": 3, "total_fee": 880.5}]
QUESTION = (
    "帮我筛一下短期内在多家不同定点医院或药店高频反复开取同一种慢病药、"
    "累计购药量明显超出常规用药周期的参保人名单，按涉案总金额从高到低排前 10，"
    "把涉及的机构数、购药频次和基金支付金额列出来。"
)
AMOUNT, PERSON = "「金额」列", "「参保人」主体列"
SQL_CALL = {"id": "c1", "name": "execute_audit_sql"}
DEFERRED = {"count": 1, "missing": [AMOUNT, PERSON], "hint": "【系统门禁提示｜中间结果未采纳】请继续"}


def _state(**overrides):
    state = {
        "current_turn_query": QUESTION,
        "metadata": {"user_question": QUESTION},
        "sql_history": [],
        "raw_data": "",
        "retry_count": 0,
    }
    state.update(overrides)
    return state


def _payload(sql, rows, **extra):
    return {"status": "SUCCESS", "sql_logic": sql, "data": rows, "methodology": "两阶段基线", **extra}


class TestEvidenceExtractorDeferral:
    """证据提取器对中间结果的采纳判定"""

    def test_stage_one_baseline_is_withheld_and_recorded(self):
        """第一阶段基线表不进入证据链，但 SQL 历史照常记录"""
        processed = tool_evidence_extractor.process([(SQL_CALL, _payload(BASELINE_SQL, [BASELINE_ROW]))], _state())

        assert processed.raw_data == ""
        assert processed.has_error is False
        assert processed.evidence_deferral["count"] == 1
        assert processed.evidence_deferral["missing"] == [AMOUNT, PERSON]
        assert "不作为最终取证证据" in processed.evidence_deferral["hint"]
        assert processed.sql_history == [BASELINE_SQL]

    def test_final_result_in_next_round_is_accepted_and_clears_deferral(self):
        prior = _state(sql_history=[BASELINE_SQL], metadata={"user_question": QUESTION, EVIDENCE_DEFERRAL_KEY: DEFERRED})

        processed = tool_evidence_extractor.process([(SQL_CALL, _payload(FINAL_SQL, FINAL_ROWS))], prior)

        assert "psn_no" in processed.raw_data
        assert processed.evidence_deferral is None
        assert processed.sql_history == [BASELINE_SQL, FINAL_SQL]

    def test_deferral_budget_exhausted_falls_back_to_current_behaviour(self):
        """已达单轮推迟上限：停止继续推迟，同时保留未覆盖要素标记以阻止误报零违规"""
        prior = _state(metadata={
            "user_question": QUESTION,
            EVIDENCE_DEFERRAL_KEY: {"count": MAX_INTENT_DEFERRALS_PER_TURN, "hint": "x"},
        })

        processed = tool_evidence_extractor.process([(SQL_CALL, _payload(BASELINE_SQL, [BASELINE_ROW]))], prior)

        assert processed.evidence_deferral is None
        assert "p95_buy_cnt" in processed.raw_data
        assert processed.unresolved_intent_facets == [AMOUNT, PERSON]

    def test_deferral_budget_exhausted_clears_unresolved_when_answered(self):
        """推迟上限已耗尽但最终 SQL 正确覆盖了诉求时，不标记未解决"""
        prior = _state(metadata={
            "user_question": QUESTION,
            EVIDENCE_DEFERRAL_KEY: {"count": MAX_INTENT_DEFERRALS_PER_TURN, "hint": "x"},
        })

        processed = tool_evidence_extractor.process([(SQL_CALL, _payload(FINAL_SQL, FINAL_ROWS))], prior)

        assert processed.evidence_deferral is None
        assert processed.unresolved_intent_facets == []

    @pytest.mark.parametrize(
        "overrides",
        [
            {"retry_count": 1},  # 重试预算已耗尽
            {"sql_history": [BASELINE_SQL, BASELINE_SQL]},  # 复读机
        ],
    )
    def test_no_loop_headroom_accepts_evidence(self, overrides):
        processed = tool_evidence_extractor.process([(SQL_CALL, _payload(BASELINE_SQL, [BASELINE_ROW]))], _state(**overrides))

        assert processed.evidence_deferral is None
        assert "p95_buy_cnt" in processed.raw_data

    def test_error_batch_keeps_existing_failure_path(self):
        """本批存在显式报错时不介入：另一条结果照旧入库，由既有失败处理接管"""
        errored = {"id": "c2", "name": "execute_audit_sql"}
        error_payload = {"status": "ERROR", "error_message": "boom", "sql_logic": BASELINE_SQL}

        processed = tool_evidence_extractor.process(
            [(SQL_CALL, _payload(BASELINE_SQL, [BASELINE_ROW])), (errored, error_payload)], _state()
        )

        assert processed.has_error is True
        assert processed.evidence_deferral is None
        assert "p95_buy_cnt" in processed.raw_data

    @pytest.mark.parametrize(
        "call, payload",
        [
            # 非 SQL 形态的 sql_logic (Cypher) 不参与判定
            (
                {"id": "g1", "name": "federated_graph_sideloader"},
                {"status": "SUCCESS", "sql_logic": "MATCH (p:Person)-[:NEXT_VISIT]->(h) RETURN count(*) AS visits", "data": [{"visits": 3}]},
            ),
            # 探针查询沿用既有隔离逻辑
            (SQL_CALL, {"status": "SUCCESS", "sql_logic": "SELECT count(*) FROM fqz_fymx_test", "data": "2138354"}),
        ],
    )
    def test_non_sql_and_probe_results_are_not_deferred(self, call, payload):
        processed = tool_evidence_extractor.process([(call, payload)], _state())

        assert processed.evidence_deferral is None
        assert processed.has_error is False

    @pytest.mark.parametrize(
        "payload",
        [
            # 规则算子的证据信封字段
            {"status": "SUCCESS", "sql_logic": BASELINE_SQL, "raw_evidence": [BASELINE_ROW]},
            # 工具以 JSON 字符串回传
            json.dumps(_payload(BASELINE_SQL, [BASELINE_ROW]), ensure_ascii=False),
        ],
    )
    def test_other_payload_shapes_are_covered(self, payload):
        processed = tool_evidence_extractor.process([(SQL_CALL, payload)], _state())

        assert processed.raw_data == ""
        assert processed.evidence_deferral["missing"] == [AMOUNT, PERSON]

    def test_question_is_resolved_from_messages_when_absent_in_state(self):
        processed = tool_evidence_extractor.process(
            [(SQL_CALL, _payload(BASELINE_SQL, [BASELINE_ROW]))], {"messages": [HumanMessage(content=QUESTION)]}
        )

        assert processed.evidence_deferral["missing"] == [AMOUNT, PERSON]


class TestDeferralLifecycle:
    """推迟状态在图中的流转"""

    def test_router_returns_to_sqlexec_after_deferral_and_locks_after_accept(self):
        messages = [
            AIMessage(content="", tool_calls=[{"id": "c1", "name": "execute_audit_sql", "args": {"sql": BASELINE_SQL}}]),
            ToolMessage(content="...", tool_call_id="c1"),
        ]
        deferred = {
            "sql_validated": True, "raw_data": "", "error_log": None, "retry_count": 0,
            "tool_step_count": 1, "messages": messages, "metadata": {EVIDENCE_DEFERRAL_KEY: DEFERRED},
        }
        assert route_sqlexec_post(deferred) == "SQLEXEC"

        accepted = {**deferred, "raw_data": '[{"psn_no": "P1"}]', "metadata": {EVIDENCE_DEFERRAL_KEY: None}}
        assert route_sqlexec_post(accepted) == "CONSOLIDATOR"

    def test_coder_final_patch_refreshes_deferral_metadata(self):
        tracer = SimpleNamespace(to_legacy_list=lambda: [])
        base_processed = {
            "raw_data": "", "evidence_row_count": 0, "sql_query": BASELINE_SQL,
            "sql_history": [BASELINE_SQL], "methodology": "两阶段基线", "tool_msgs": [],
            "has_error": False, "error_msg": "", "is_infra_error": False, "retrieved_citations": [],
        }
        state = _state(metadata={"user_question": QUESTION, "tenant_id": "T1"})

        deferred_patch = AuditCoderAgent()._build_final_state_patch(
            state, {**base_processed, "evidence_deferral": DEFERRED}, AIMessage(content=""), 0, False, tracer
        )
        assert deferred_patch["metadata"][EVIDENCE_DEFERRAL_KEY] == DEFERRED
        assert deferred_patch["metadata"]["tenant_id"] == "T1"  # 既有 metadata 键不受影响
        assert deferred_patch["sql_validated"] is True
        assert deferred_patch["retry_count"] == 0

        accepted_patch = AuditCoderAgent()._build_final_state_patch(
            state, {**base_processed, "raw_data": '[{"psn_no": "P1"}]', "evidence_deferral": None},
            AIMessage(content=""), 0, False, tracer
        )
        assert accepted_patch["metadata"][EVIDENCE_DEFERRAL_KEY] is None

    def test_coder_prompt_appends_hint_right_after_history(self):
        """提示紧随工具结果所在的消息块之后、物理蓝图后缀之前；无推迟时不注入"""
        state = {"current_turn_query": QUESTION, "messages": [HumanMessage(content=QUESTION)]}

        payload = assemble_coder_prompt(state, metadata={EVIDENCE_DEFERRAL_KEY: DEFERRED})
        contents = [getattr(m, "content", "") for m in payload.prompt_messages]
        hint_index = contents.index(DEFERRED["hint"])
        assert isinstance(payload.prompt_messages[hint_index], HumanMessage)
        assert contents.index(QUESTION) < hint_index
        assert contents[-1].lstrip().startswith("## 物理蓝图")  # 模板既有的后缀位置不变

        plain = assemble_coder_prompt(state, metadata={})
        assert DEFERRED["hint"] not in [getattr(m, "content", "") for m in plain.prompt_messages]

    def test_fast_route_fallback_carries_deferral_into_llm_path(self):
        state = {"metadata": {"fast_route_id": "R1"}, "sql_history": []}

        result = _apply_zero_row_fallback(
            state, state["metadata"], "R1", {"sql_query": "SELECT 1", "evidence_deferral": DEFERRED}
        )

        assert result.fallback_to_llm is True
        assert "fast_route_id" not in state["metadata"]
        assert state["metadata"][EVIDENCE_DEFERRAL_KEY] == DEFERRED

    def test_turn_reset_clears_deferral(self):
        patch = create_turn_reset_patch(
            {
                "metadata": {
                    "user_question": "q",
                    EVIDENCE_DEFERRAL_KEY: DEFERRED,
                    INTENT_UNRESOLVED_KEY: [AMOUNT, PERSON],
                }
            }
        )
        assert patch["metadata"][EVIDENCE_DEFERRAL_KEY] is None
        assert patch["metadata"][INTENT_UNRESOLVED_KEY] is None
        assert patch["metadata"]["user_question"] == "q"

    @pytest.mark.asyncio
    async def test_unresolved_intent_forces_restricted_even_with_raw_data_and_zero_count(self):
        """推迟预算耗尽且仅有基线残表时，严禁落入合规零发现模板"""
        state = {
            "sql_query": BASELINE_SQL,
            "sql_validated": True,
            "retry_count": 0,
            "error_log": None,
            "messages": [AIMessage(content="## 核查结果\n本次已输出基线汇总供参考。" * 3)],
            "metadata": {
                "user_question": QUESTION,
                EVIDENCE_DEFERRAL_KEY: None,
                INTENT_UNRESOLVED_KEY: [AMOUNT, PERSON],
            },
        }
        conclusion, is_restricted = await resolve_conclusion(
            state=state,
            raw_data_list=[{"p95_baseline": float("nan"), "combo_cnt": 0}],
            hard_count=0,
            hard_sum=0.0,
        )
        assert is_restricted is True
        assert "未产出确切违规结论" in conclusion
        assert "未发现任何违规异常单据" not in conclusion

    def test_unresolved_deferral_forces_restricted_report(self):
        """推迟后未取得证据：即使 sql_validated=True 且无报错，也不得落入合规零发现模板"""
        state = {
            "sql_query": BASELINE_SQL, "sql_validated": True, "retry_count": 0, "error_log": None,
            "metadata": {EVIDENCE_DEFERRAL_KEY: DEFERRED},
        }
        assert _detect_restricted_mode(state, [], 1) is True
        assert _detect_restricted_mode(state, FINAL_ROWS, 1) is False

        resolved = {**state, "metadata": {EVIDENCE_DEFERRAL_KEY: None}}
        assert _detect_restricted_mode(resolved, [], 1) is False


class TestCoderExecution:
    """Coder 单轮执行闭环：推迟采纳不得被零发现反思诊断误判为失败"""

    @contextmanager
    def _mocked_coder(self, agent, sql, tool_results):
        """以打桩的 LLM、工具与门控驱动 coder_agent.execute，并交出执行后门控的探针"""
        fake_tool = SimpleNamespace(name="execute_audit_sql")
        ai_msg = AIMessage(content="", tool_calls=[{"id": "c1", "name": "execute_audit_sql", "args": {"sql": sql}}])
        gate_spy = MagicMock(return_value=SimpleNamespace(passed=True))
        with (
            patch("domains.hsa.agents.coder_agent.skill_registry.get_all_skills", return_value=[fake_tool]),
            patch("domains.hsa.agents.coder_agent.permission_manager.filter_skills", return_value=[fake_tool]),
            patch(
                "domains.hsa.agents.coder_agent.execute_fast_route_bypass",
                new=AsyncMock(return_value=SimpleNamespace(handled=False, fallback_to_llm=False)),
            ),
            patch(
                "domains.hsa.agents.coder_agent.assemble_coder_prompt",
                return_value=SimpleNamespace(prompt_messages=[HumanMessage(content="p")], audit_intent=None),
            ),
            patch(
                "domains.hsa.agents.coder_agent.coordinate_coder_inference",
                new=AsyncMock(return_value=SimpleNamespace(has_tool_calls=True, response=ai_msg)),
            ),
            patch("domains.hsa.agents.coder_agent.check_pre_execution_gate", return_value=SimpleNamespace(passed=True)),
            patch("domains.hsa.agents.coder_agent.check_post_execution_gate", new=gate_spy),
            patch.object(agent, "_invoke_tools_parallel", new=AsyncMock(return_value=tool_results)),
        ):
            yield gate_spy

    @pytest.mark.asyncio
    async def test_deferred_round_skips_post_execution_gate(self):
        """证据被推迟后为空：若仍送入执行后门控，零命中类原型的反思诊断会判「本次查询返回 0 行」而失败"""
        agent = AuditCoderAgent(max_retries=3)
        results = [(SQL_CALL, _payload(BASELINE_SQL, [BASELINE_ROW]))]

        with self._mocked_coder(agent, BASELINE_SQL, results) as gate_spy:
            patch_out = await agent.execute(_state(session_id="sess-defer", messages=[HumanMessage(content=QUESTION)]), config={})

        gate_spy.assert_not_called()
        assert patch_out["error_log"] is None
        assert patch_out["retry_count"] == 0
        assert patch_out["raw_data"] == ""
        assert patch_out["metadata"][EVIDENCE_DEFERRAL_KEY]["count"] == 1

    @pytest.mark.asyncio
    async def test_answered_round_still_goes_through_post_execution_gate(self):
        agent = AuditCoderAgent(max_retries=3)
        results = [(SQL_CALL, _payload(FINAL_SQL, FINAL_ROWS))]

        with self._mocked_coder(agent, FINAL_SQL, results) as gate_spy:
            patch_out = await agent.execute(_state(session_id="sess-final", messages=[HumanMessage(content=QUESTION)]), config={})

        gate_spy.assert_called_once()
        assert "psn_no" in patch_out["raw_data"]
        assert patch_out["metadata"][EVIDENCE_DEFERRAL_KEY] is None

    @pytest.mark.asyncio
    async def test_sql_error_skips_post_execution_zero_row_reflection(self):
        """SQL 执行已报错时不得被 0 行业务反思覆盖，应保留真实报错交给 CRITIC 纠偏。"""
        agent = AuditCoderAgent(max_retries=3)
        results = [
            (
                SQL_CALL,
                {
                    "status": "ERROR",
                    "error_message": "Code: 215. Column 'psn_no' is not under aggregate function",
                    "sql_logic": FINAL_SQL,
                },
            )
        ]

        with self._mocked_coder(agent, FINAL_SQL, results) as gate_spy:
            patch_out = await agent.execute(_state(session_id="sess-err", messages=[HumanMessage(content=QUESTION)]), config={})

        gate_spy.assert_not_called()
        assert "Code: 215" in (patch_out["error_log"] or "")
        assert patch_out["retry_count"] == 1
