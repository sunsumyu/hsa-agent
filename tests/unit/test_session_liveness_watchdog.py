import asyncio
from unittest.mock import MagicMock

import pytest

from app.api.stream_watchdog import StreamIdleTimeoutError, iter_events_with_watchdog
from app.infra.redis_client import RedisClient
from domains.hsa.multi_agent.contracts import SubTaskSpec
from domains.hsa.multi_agent.sql_auditor_agent import SQLAuditorSubagent


@pytest.mark.unit
@pytest.mark.asyncio
async def test_sql_auditor_subtask_timeout_does_not_block_siblings():
    async def flaky_coder(state, config):
        q = state.get("current_turn_query", "")
        if "slow" in q:
            await asyncio.sleep(0.5)
        return {
            "sql_query": "SELECT 1",
            "raw_data": '[{"cnt": 1, "amt": 10.0}]',
            "sql_validated": True,
        }

    auditor = SQLAuditorSubagent(coder_executor=flaky_coder, subtask_timeout_s=0.05)
    subtasks = [
        SubTaskSpec(subtask_id="fast", focus_title="快速维度", query_instruction="fast query"),
        SubTaskSpec(subtask_id="slow", focus_title="慢维度", query_instruction="slow query"),
    ]
    artifacts = await auditor.run_parallel(subtasks, session_id="sess-timeout")

    assert len(artifacts) == 2
    assert artifacts[0].validated is True
    assert artifacts[1].validated is False
    assert "超时" in (artifacts[1].error or "")


@pytest.mark.unit
@pytest.mark.asyncio
async def test_stream_watchdog_emits_heartbeat_without_cancelling_generator():
    async def slow_stream():
        await asyncio.sleep(0.06)
        yield {"step": 1}
        await asyncio.sleep(0.01)
        yield {"step": 2}

    seen = []
    async for is_hb, event in iter_events_with_watchdog(
        slow_stream(), idle_timeout_s=0.5, heartbeat_interval_s=0.02
    ):
        seen.append((is_hb, event))

    heartbeats = [item for item in seen if item[0]]
    events = [item[1] for item in seen if not item[0]]
    assert len(heartbeats) >= 1
    assert events == [{"step": 1}, {"step": 2}]


@pytest.mark.unit
@pytest.mark.asyncio
async def test_stream_watchdog_raises_idle_timeout_when_stalled():
    async def stalled_stream():
        yield {"step": 1}
        await asyncio.sleep(1.0)
        yield {"step": 2}

    events = []
    with pytest.raises(StreamIdleTimeoutError):
        async for is_hb, event in iter_events_with_watchdog(
            stalled_stream(), idle_timeout_s=0.08, heartbeat_interval_s=0.02
        ):
            if not is_hb:
                events.append(event)

    assert events == [{"step": 1}]


@pytest.mark.unit
@pytest.mark.asyncio
async def test_redis_async_dist_lock_renews_and_releases():
    client = RedisClient.__new__(RedisClient)
    client.is_connected = True
    mock_redis = MagicMock()
    mock_redis.set.return_value = True
    mock_redis.eval.return_value = 1
    client.client = mock_redis

    async with client.async_dist_lock("sess-renew", timeout=3, renew_interval=0.02) as acquired:
        assert acquired is True
        await asyncio.sleep(0.07)

    eval_scripts = [call.args[0] for call in mock_redis.eval.call_args_list]
    assert any("expire" in script for script in eval_scripts)
    assert any("del" in script for script in eval_scripts)
