"""
app/core/sandbox/fake_adapter.py
================================
纯内存 FakeSandboxAdapter（仅限单元测试与离线契约验证）。

严格复用 validate_request 与 truncate_text_bytes，保证测试面与真实适配器一致。
"""

from __future__ import annotations

import time
from typing import Callable, Optional

from app.core.sandbox.contracts import SandboxRequest, SandboxResult
from app.core.sandbox.input_guard import truncate_text_bytes, validate_request

FakeHandler = Callable[[SandboxRequest], SandboxResult]


class FakeSandboxAdapter:
    """可注入行为的离线沙盒适配器，零子进程、零网络、零外部依赖。"""

    def __init__(self, handler: Optional[FakeHandler] = None) -> None:
        self._handler = handler
        self.calls: list[SandboxRequest] = []

    async def run(self, request: SandboxRequest) -> SandboxResult:
        validate_request(request)
        self.calls.append(request)

        start = time.perf_counter()
        if self._handler is not None:
            raw_result = self._handler(request)
        else:
            raw_result = SandboxResult(exit_code=0, stdout="ok", stderr="", artifacts={}, backend="fake")

        stdout, _ = truncate_text_bytes(raw_result.stdout, request.max_log_bytes)
        stderr, _ = truncate_text_bytes(raw_result.stderr, request.max_log_bytes)

        bounded_artifacts: dict[str, bytes] = {}
        total_bytes = 0
        for name, data in raw_result.artifacts.items():
            if total_bytes + len(data) <= request.max_output_bytes:
                bounded_artifacts[name] = data
                total_bytes += len(data)

        elapsed_ms = (time.perf_counter() - start) * 1000.0
        return SandboxResult(
            exit_code=raw_result.exit_code,
            stdout=stdout,
            stderr=stderr,
            artifacts=bounded_artifacts,
            timed_out=raw_result.timed_out,
            oom_killed=raw_result.oom_killed,
            duration_ms=raw_result.duration_ms or elapsed_ms,
            backend=raw_result.backend or "fake",
        )
