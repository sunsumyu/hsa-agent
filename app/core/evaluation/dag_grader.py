"""
app/core/evaluation/dag_grader.py
=================================
Zero-LLM deterministic DAG tool-trajectory and conditional-branch grader.

Verifies:
1. Required tools/steps are all present (order-independent unless constrained by edges).
2. Directed data-dependency edges (prerequisite -> dependent) are respected, while
   independent branches may execute in any order or in parallel without false negatives.
3. Forbidden tools and early-stop conditional branches are enforced.
"""

from __future__ import annotations

from collections import defaultdict, deque
from typing import Dict, List, Sequence, Tuple

from pydantic import BaseModel, Field

from app.core.evaluation.models import ToolCallTrace


class EarlyStopRule(BaseModel):
    """Conditional branching rule triggered when a domain signal is observed."""

    trigger_signal: str
    forbidden_after_trigger: List[str] = Field(default_factory=list)
    required_after_trigger: List[str] = Field(default_factory=list)


class ToolDagSpec(BaseModel):
    """Declarative DAG specification for expected agent tool trajectory."""

    required_nodes: List[str] = Field(default_factory=list)
    dependencies: List[Tuple[str, str]] = Field(default_factory=list)
    forbidden_nodes: List[str] = Field(default_factory=list)
    early_stop_rules: List[EarlyStopRule] = Field(default_factory=list)


class DagGradeResult(BaseModel):
    """Structured diagnostic output from deterministic DAG trajectory grading."""

    passed: bool
    node_coverage: float = 1.0
    missing_nodes: List[str] = Field(default_factory=list)
    forbidden_called: List[str] = Field(default_factory=list)
    dependency_violations: List[str] = Field(default_factory=list)
    branch_violations: List[str] = Field(default_factory=list)
    failure_reasons: List[str] = Field(default_factory=list)


def _has_cycle(edges: Sequence[Tuple[str, str]]) -> bool:
    """Detect whether dependency edges form a cycle using Kahn's algorithm."""
    if not edges:
        return False
    indegree: Dict[str, int] = defaultdict(int)
    adj: Dict[str, List[str]] = defaultdict(list)
    nodes = set()
    for src, dst in edges:
        nodes.add(src)
        nodes.add(dst)
        adj[src].append(dst)
        indegree[dst] += 1
        indegree.setdefault(src, 0)

    queue = deque(n for n in nodes if indegree[n] == 0)
    visited = 0
    while queue:
        cur = queue.popleft()
        visited += 1
        for nxt in adj[cur]:
            indegree[nxt] -= 1
            if indegree[nxt] == 0:
                queue.append(nxt)
    return visited != len(nodes)


def grade_tool_dag(
    tool_sequence: Sequence[str],
    spec: ToolDagSpec,
    *,
    triggered_signals: Sequence[str] = (),
) -> DagGradeResult:
    """Grade an observed tool call sequence against a DAG and conditional branch spec."""
    if _has_cycle(spec.dependencies):
        raise ValueError("ToolDagSpec.dependencies contains a cycle; must be a valid DAG.")

    observed = list(tool_sequence)
    observed_set = set(observed)
    first_pos: Dict[str, int] = {}
    for idx, name in enumerate(observed):
        first_pos.setdefault(name, idx)

    missing = [n for n in spec.required_nodes if n not in observed_set]
    forbidden_called = [n for n in spec.forbidden_nodes if n in observed_set]

    dep_violations: List[str] = []
    for prereq, dependent in spec.dependencies:
        if dependent in first_pos:
            if prereq not in first_pos:
                dep_violations.append(f"{dependent} called without prerequisite {prereq}")
            elif first_pos[prereq] > first_pos[dependent]:
                dep_violations.append(
                    f"{dependent} (pos {first_pos[dependent]}) called before {prereq} (pos {first_pos[prereq]})"
                )

    signal_set = set(triggered_signals)
    branch_violations: List[str] = []
    for rule in spec.early_stop_rules:
        if rule.trigger_signal not in signal_set:
            continue
        for forbidden in rule.forbidden_after_trigger:
            if forbidden in observed_set:
                branch_violations.append(
                    f"signal={rule.trigger_signal}: forbidden step '{forbidden}' executed"
                )
        for req in rule.required_after_trigger:
            if req not in observed_set:
                branch_violations.append(
                    f"signal={rule.trigger_signal}: required step '{req}' missing"
                )

    req_total = len(spec.required_nodes)
    coverage = 1.0 if req_total == 0 else round((req_total - len(missing)) / req_total, 4)

    reasons: List[str] = []
    if missing:
        reasons.append(f"缺少必要步骤: {', '.join(missing)}")
    if forbidden_called:
        reasons.append(f"触发禁止步骤: {', '.join(forbidden_called)}")
    reasons.extend(dep_violations)
    reasons.extend(branch_violations)

    passed = not (missing or forbidden_called or dep_violations or branch_violations)
    return DagGradeResult(
        passed=passed,
        node_coverage=coverage,
        missing_nodes=missing,
        forbidden_called=forbidden_called,
        dependency_violations=dep_violations,
        branch_violations=branch_violations,
        failure_reasons=reasons,
    )


def grade_tool_traces_dag(
    traces: Sequence[ToolCallTrace],
    spec: ToolDagSpec,
    *,
    triggered_signals: Sequence[str] = (),
    only_succeeded: bool = False,
) -> DagGradeResult:
    """Adapter that grades `ToolCallTrace` records directly against `ToolDagSpec`."""
    seq = [
        t.tool_name
        for t in traces
        if (not only_succeeded or t.final_succeeded)
    ]
    return grade_tool_dag(seq, spec, triggered_signals=triggered_signals)
