"""
9 大业务领域共用的极简教学内核（离线、纯标准库）。

对应生产仓库 `cores/base.py` 与 `app/api/egress/` 的核心契约：
1. `GateResult` / `check_gates`：在执行高风险动作前做确定性校验；
2. `Decision` / `DomainPlugin`：统一描述每个业务域的“规则判定 + 校验门禁 + 人工确认 + 输出过滤”；
3. `run_domain`：同一套运行主干驱动全部 9 个业务场景，证明“换业务只换插件，不改主干”。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional


@dataclass(frozen=True)
class GateResult:
    """单项确定性检查的结果。"""

    passed: bool
    reason: str = ""
    need_human: bool = False


@dataclass(frozen=True)
class RunResult:
    """一次业务请求的统一输出结构。"""

    domain: str
    status: str  # "done" | "pending_human" | "blocked"
    public_reply: str
    blocked_reason: str = ""
    redacted_fields: List[str] = field(default_factory=list)
    internal_trace: Dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class DomainPlugin:
    """单个业务领域的插件定义。"""

    key: str
    title: str
    summary: str
    check_input: Callable[[Dict[str, Any]], GateResult]
    execute: Callable[[Dict[str, Any]], Dict[str, Any]]
    filter_output: Callable[[Dict[str, Any]], tuple[str, List[str]]]


def run_domain(plugin: DomainPlugin, payload: Dict[str, Any], *, human_approved: bool = False) -> RunResult:
    """共用执行主干：输入检查 -> 业务执行 -> 输出过滤。"""
    gate = plugin.check_input(payload)
    if not gate.passed:
        if gate.need_human and not human_approved:
            return RunResult(
                domain=plugin.key,
                status="pending_human",
                public_reply=f"该请求需要人工确认：{gate.reason}",
                blocked_reason=gate.reason,
                internal_trace={"payload": payload, "gate": gate.reason},
            )
        if not gate.need_human:
            return RunResult(
                domain=plugin.key,
                status="blocked",
                public_reply=f"已拦截：{gate.reason}",
                blocked_reason=gate.reason,
                internal_trace={"payload": payload, "gate": gate.reason},
            )

    raw_result = plugin.execute(payload)
    public_reply, redacted = plugin.filter_output(raw_result)
    return RunResult(
        domain=plugin.key,
        status="done",
        public_reply=public_reply,
        redacted_fields=redacted,
        internal_trace=raw_result,
    )
