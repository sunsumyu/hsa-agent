"""Unit tests for Time Travel checkpoint_id fork in GraphStateOrchestrator."""

from types import SimpleNamespace
import pytest

from domains.hsa.orchestration.graph_state_orchestrator import fork_session_thread


class _FakeExecutor:
    def __init__(self):
        self.get_calls = []
        self.update_calls = []

    async def aget_state(self, config):
        self.get_calls.append(config)
        return SimpleNamespace(values={"tasks": ["step1"], "sql_query": "SELECT 1"})

    async def aupdate_state(self, config, values):
        self.update_calls.append((config, values))


@pytest.mark.unit
@pytest.mark.asyncio
async def test_fork_session_thread_passes_checkpoint_id():
    fake = _FakeExecutor()
    res = await fork_session_thread(
        "sess_src",
        "sess_dst",
        executor=fake,
        checkpoint_id="ckpt_42",
    )
    assert res["status"] == "success"
    assert fake.get_calls == [{"configurable": {"thread_id": "sess_src", "checkpoint_id": "ckpt_42"}}]
    assert fake.update_calls[0][0] == {"configurable": {"thread_id": "sess_dst"}}
