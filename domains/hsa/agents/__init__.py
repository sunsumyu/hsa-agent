"""
domains/hsa/agents
==================
HSA Domain-Specific Multi-Agent Roles:
- CoderAgent / AuditCoderAgent: ClickHouse SQL generator with self-healing tool execution
- PlannerAgent / AuditPlannerAgent: Medical audit intent decomposition and table routing
- ReflectionAgent / AuditReflectionAgent: Quality gating and error diagnosis
- ConsolidatorAgent / AuditConsolidatorAgent: Experience mining and knowledge distillation
"""

from domains.hsa.agents.coder_agent import AuditCoderAgent
from domains.hsa.agents.planner_agent import AuditPlannerAgent
from domains.hsa.agents.reflection_agent import AuditReflectionAgent
from domains.hsa.agents.consolidator_agent import AuditConsolidatorAgent

# Standardized aliases
CoderAgent = AuditCoderAgent
PlannerAgent = AuditPlannerAgent
ReflectionAgent = AuditReflectionAgent
ConsolidatorAgent = AuditConsolidatorAgent

__all__ = [
    "AuditCoderAgent",
    "AuditPlannerAgent",
    "AuditReflectionAgent",
    "AuditConsolidatorAgent",
    "CoderAgent",
    "PlannerAgent",
    "ReflectionAgent",
    "ConsolidatorAgent",
]
