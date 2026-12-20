"""Offline unit tests for app/core/sandbox/python_analysis.py."""

from __future__ import annotations

import json

import pytest

from app.core.sandbox import (
    FakeSandboxAdapter,
    SandboxInputRejectedError,
    SandboxRequest,
    SandboxResult,
    SandboxUnavailableError,
)
from app.core.sandbox.python_analysis import (
    DEFAULT_MAX_SCRIPT_BYTES,
    run_python_analysis_in_sandbox,
)


@pytest.mark.asyncio
async def test_rejects_empty_or_oversized_script():
    adapter = FakeSandboxAdapter()
    with pytest.raises(SandboxInputRejectedError):
        await run_python_analysis_in_sandbox("   ", executor=adapter)
    with pytest.raises(SandboxInputRejectedError):
        await run_python_analysis_in_sandbox("x" * (DEFAULT_MAX_SCRIPT_BYTES + 1), executor=adapter)


@pytest.mark.asyncio
async def test_rejects_unsafe_snapshot_filename_or_extension():
    adapter = FakeSandboxAdapter()
    with pytest.raises(SandboxInputRejectedError):
        await run_python_analysis_in_sandbox(
            "print(1)",
            snapshot_name="../leak.csv",
            snapshot_bytes=b"a,b\n1,2\n",
            executor=adapter,
        )
    with pytest.raises(SandboxInputRejectedError):
        await run_python_analysis_in_sandbox(
            "print(1)",
            snapshot_name="payload.exe",
            snapshot_bytes=b"MZ",
            executor=adapter,
        )


@pytest.mark.asyncio
async def test_runs_script_with_readonly_snapshot_and_parses_metrics_json():
    def _handler(req: SandboxRequest) -> SandboxResult:
        assert req.kind == "python_analysis"
        assert req.command == ("python", "/in/analysis.py")
        assert "analysis.py" in req.input_files
        assert req.input_files["data.csv"] == b"id,amt\n1,12.5\n"
        return SandboxResult(
            exit_code=0,
            stdout="done",
            stderr="",
            artifacts={"metrics.json": json.dumps({"anomaly_count": 3}).encode("utf-8")},
            backend="fake",
        )

    res = await run_python_analysis_in_sandbox(
        "print('done')",
        snapshot_name="data.csv",
        snapshot_bytes=b"id,amt\n1,12.5\n",
        executor=FakeSandboxAdapter(handler=_handler),
    )
    assert res.exit_code == 0
    assert res.metrics == {"anomaly_count": 3}
    assert res.backend == "fake"


@pytest.mark.asyncio
async def test_fails_closed_when_no_sandbox_configured():
    with pytest.raises(SandboxUnavailableError):
        await run_python_analysis_in_sandbox("print(1)")
