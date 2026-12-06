"""
app/core/gates.py
=================
[V154.0] 自适应质量门控 (Adaptive Quality Gates)

负责根据消息元数据和内容评估执行质量，为 LangGraph 提供动态路由依据。
"""

from typing import Dict, Any
from langchain_core.messages import BaseMessage

class QualityGate:
    """
    [Matt Pocock Deep Module / Facade]
    质量门控门面：利用审计元数据驱动自愈逻辑，为图调度提供统一门控接缝。
    """
    
    @staticmethod
    def evaluate_response(message: BaseMessage) -> float:
        """评估响应质量置信度 (0.0 ~ 1.0)，委托 `risk_confidence_evaluator` 综合错误标记与内容完整性打分。"""
        from app.core.guardrails.risk_confidence_evaluator import evaluate_response_confidence
        return evaluate_response_confidence(message)

    @staticmethod
    def evaluate_risk(state: Dict[str, Any]) -> float:
        """评估当前审计状态的操作风险评分 (0.0 ~ 1.0)，用于判断是否触发人工介入审批。"""
        from app.core.guardrails.risk_confidence_evaluator import evaluate_execution_risk
        return evaluate_execution_risk(state)

    @staticmethod
    def should_trigger_human_approval(state: Dict[str, Any]) -> bool:
        """在 SQLEXEC 路由阶段判断是否因高风险操作需挂起进入 HUMAN_APPROVAL (HITL)。"""
        from app.core.guardrails.risk_confidence_evaluator import should_trigger_human_approval
        return should_trigger_human_approval(state)

    @staticmethod
    def should_trigger_critic(state: Dict[str, Any]) -> bool:
        """在 SQLEXEC 路由阶段判断是否需跳转 CRITIC 节点触发自愈诊断。"""
        from app.core.guardrails.risk_confidence_evaluator import should_trigger_critic
        return should_trigger_critic(state)

    @staticmethod
    def validate_intent(state: Dict[str, Any]) -> Dict[str, Any]:
        """[Gate 1] 在 PLANNER 节点后调用：校验拆解任务与方法论是否偏离用户原始提问意图。

        Returns:
            `{"passed": bool, "error": Optional[str], ...}`
        """
        from app.core.guardrails.pipeline_gates import guard_intent_alignment
        return guard_intent_alignment(state)

    @staticmethod
    def validate_sql_semantics(state, sql: str) -> Dict[str, Any]:
        """[Gate 2] 在 Coder 生成 SQL 后、物理执行前调用：校验 SQL 语义与审计原型规则（GROUP BY/LIMIT 等）一致性。

        Args:
            state: 审计状态字典
            sql: 待执行的 SQL 语句

        Returns:
            {"passed": bool, "error": str or None, "warnings": List[str]}
        """
        from app.core.guardrails.pipeline_gates import guard_sql_semantics
        return guard_sql_semantics(state, sql)

    @staticmethod
    def validate_result_matching(state) -> Dict[str, Any]:
        """[Gate 3] 在 SQLEXEC 执行完成后调用：校验返回的 `raw_data` 列结构与粒度是否匹配原始审计目标。"""
        from app.core.guardrails.pipeline_gates import guard_result_matching
        return guard_result_matching(state)
