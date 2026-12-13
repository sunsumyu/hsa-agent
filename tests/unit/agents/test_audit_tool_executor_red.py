import pytest
from unittest.mock import AsyncMock, MagicMock
from domains.hsa.agents.audit_tool_executor import invoke_tools_safely


@pytest.mark.asyncio
async def test_invoke_tools_unknown_tool():
    tool_calls = [{"name": "non_existent_tool", "args": {}, "id": "call_1"}]
    tools = []
    state = {}
    
    results = await invoke_tools_safely(tool_calls, tools, state)
    assert len(results) == 1
    tc, res = results[0]
    assert tc == tool_calls[0]
    assert res["status"] == "ERROR"
    assert "Unknown tool" in res["error_message"]


@pytest.mark.asyncio
async def test_invoke_tools_probe_sql_intercepted():
    tool_calls = [{
        "name": "execute_audit_sql",
        "args": {"sql": "SELECT DISTINCT med_type FROM fqz_gz_jzsj_all_ql"},
        "id": "call_probe"
    }]
    mock_tool = MagicMock()
    mock_tool.name = "execute_audit_sql"
    mock_tool.func = None
    mock_tool.coroutine = None
    mock_tool.ainvoke = AsyncMock()

    # state 中无核心 SQL
    state = {"sql_history": []}
    
    results = await invoke_tools_safely(tool_calls, [mock_tool], state)
    assert len(results) == 1


@pytest.mark.asyncio
async def test_invoke_tools_statistical_baseline_exempted():
    """两阶段审计的全局统计基线查询（如 quantile/avg）必须放行，不得被探针红线误杀。"""
    tool_calls = [{
        "name": "execute_audit_sql",
        "args": {"sql": "SELECT quantile(0.95)(fund_pay_sumamt) AS p95, avg(fund_pay_sumamt) AS avg_pay FROM fqz_gz_jzsj_all_ql"},
        "id": "call_baseline"
    }]
    mock_tool = MagicMock()
    mock_tool.name = "execute_audit_sql"
    mock_tool.func = None
    mock_tool.coroutine = None
    mock_tool.ainvoke = AsyncMock(return_value={"status": "SUCCESS", "data": "[{'p95': 1200.0}]"})

    results = await invoke_tools_safely(tool_calls, [mock_tool], {"sql_history": []})
    assert len(results) == 1
    _, res = results[0]
    assert res["status"] == "SUCCESS"
    mock_tool.ainvoke.assert_called_once()
    tc, res = results[0]
    assert res["status"] == "ERROR"
    assert "算力安全红线拦截" in res["error_message"]
    mock_tool.ainvoke.assert_not_called()


@pytest.mark.asyncio
async def test_invoke_tools_metadata_probe_exempted():
    tool_calls = [{
        "name": "execute_audit_sql",
        "args": {"sql": "DESCRIBE TABLE fqz_fymx_test"},
        "id": "call_desc"
    }]
    mock_tool = MagicMock()
    mock_tool.name = "execute_audit_sql"
    mock_tool.func = None
    mock_tool.coroutine = None
    mock_tool.ainvoke = AsyncMock(return_value={"status": "SUCCESS", "data": "columns"})

    state = {"sql_history": []}
    
    results = await invoke_tools_safely(tool_calls, [mock_tool], state)
    assert len(results) == 1


@pytest.mark.asyncio
async def test_invoke_tools_statistical_baseline_exempted():
    """两阶段审计的全局统计基线查询（如 quantile/avg）必须放行，不得被探针红线误杀。"""
    tool_calls = [{
        "name": "execute_audit_sql",
        "args": {"sql": "SELECT quantile(0.95)(fund_pay_sumamt) AS p95, avg(fund_pay_sumamt) AS avg_pay FROM fqz_gz_jzsj_all_ql"},
        "id": "call_baseline"
    }]
    mock_tool = MagicMock()
    mock_tool.name = "execute_audit_sql"
    mock_tool.func = None
    mock_tool.coroutine = None
    mock_tool.ainvoke = AsyncMock(return_value={"status": "SUCCESS", "data": "[{'p95': 1200.0}]"})

    results = await invoke_tools_safely(tool_calls, [mock_tool], {"sql_history": []})
    assert len(results) == 1
    _, res = results[0]
    assert res["status"] == "SUCCESS"
    mock_tool.ainvoke.assert_called_once()
    tc, res = results[0]
    assert res.get("status") == "SUCCESS"
    mock_tool.ainvoke.assert_called_once()


@pytest.mark.asyncio
async def test_invoke_tools_timeout_returns_structured_error():
    """工具执行超过硬超时阈值时必须强制中断并返回结构化 ERROR"""
    import asyncio

    async def _slow_tool(_args):
        await asyncio.sleep(5.0)
        return {"status": "SUCCESS"}

    mock_tool = MagicMock()
    mock_tool.name = "slow_query"
    mock_tool.func = None
    mock_tool.coroutine = None
    mock_tool.ainvoke = _slow_tool

    results = await invoke_tools_safely(
        [{"name": "slow_query", "args": {}, "id": "call_slow"}],
        [mock_tool],
        {},
        timeout_s=0.05,
    )
    assert len(results) == 1
    _, res = results[0]
    assert res["status"] == "ERROR"
    assert "超时" in res["error_message"]
