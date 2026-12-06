"""
domains/hsa/state/case_state.py
===============================
HSA (Healthcare Security Administration) Audit Case State.
Domain-specific state contract for medical insurance compliance auditing.
"""

from __future__ import annotations

from typing import Annotated, Any, Dict, List, Optional, TypedDict

from pydantic import BaseModel, Field

from app.core.state import TaskArtifacts, WorkflowState, _overwrite_list


class AuditFinding(BaseModel):
    """单条结构化医保违规发现记录（强类型 Pydantic 契约）。"""

    violation_type: str = Field(description="认定的违规类型")
    evidence: str = Field(description="证据描述，必须包含核心数值")
    amount: float = Field(description="涉及金额")
    count: int = Field(description="涉及违规次数")
    policy_basis: str = Field(description="政策依据")


class AuditReport(BaseModel):
    """最终结构化审计报告载体（含五维风控雷达分与确定性统计字段）。"""

    summary: str = Field(description="任务总结")
    findings: List[AuditFinding] = Field(description="发现列表")
    total_amount: float = Field(description="总计金额")
    finding_count: int = Field(default=0, description="发现的记录总数")
    risk_level: str = Field(description="高/中/低")
    risk_scores: Dict[str, int] = Field(
        default_factory=lambda: {
            "取证清晰度": 80,
            "经济影响": 50,
            "再犯风险": 30,
            "政策复杂性": 40,
            "发现隐蔽性": 60,
        }
    )


class AuditFeedback(BaseModel):
    """审计质证/审批反馈结构（PASS 或 REJECT 及纠偏指令）。"""

    decision: str = Field(description="判定结果: PASS 或 REJECT")
    reason: str = Field(description="拒绝或通过的详细理由")
    corrective_action: Optional[str] = Field(default=None, description="如果拒绝，给出的具体修正指令")


class AuditDomainContext(TypedDict, total=False):
    """Layer 3 医保稽核领域专属上下文：涵盖违规发现、报告、方法论、侧载临时表及多轮累积工作底稿。"""

    audit_findings: List[AuditFinding]
    structured_report: Optional[AuditReport]
    audit_feedback: Optional[AuditFeedback]
    methodology: str
    business_scope: Optional[str]
    temp_table: Optional[str]
    current_turn_query: Optional[str]
    accumulated_findings: Annotated[List[Dict[str, Any]], _overwrite_list]
    turn_type: Optional[str]
    audit_notes: Annotated[List[str], _overwrite_list]


class AuditState(WorkflowState, TaskArtifacts, AuditDomainContext):
    """完整的医保稽核 LangGraph 主图状态，由通用流程、任务产物、医保领域三层 TypedDict 组合而成。"""


# Domain alias aligning with the generic cognitive architecture
HSAAuditState = AuditState

__all__ = [
    "HSAAuditState",
    "AuditState",
    "AuditFinding",
    "AuditReport",
    "AuditFeedback",
    "AuditDomainContext",
    "WorkflowState",
    "TaskArtifacts",
]
