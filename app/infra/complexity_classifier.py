"""
Complexity Classifier Deep Module.
Adheres to Matt Pocock's Deep Module design: encapsulates domain heuristic
signals, text length thresholds, and complexity tier evaluation behind a simple API.
"""
from typing import Optional, Tuple


class ComplexityClassifier:
    """启发式复杂度分类器深模块（委派至 configs/routing_policy.yaml 决策表）"""

    @classmethod
    def classify_with_rule(cls, text: Optional[str]) -> Tuple[str, str]:
        """返回 (complexity_tier, rule_id)。"""
        from app.infra.routing_policy import get_routing_policy
        return get_routing_policy().classify_with_rule(text)

    @classmethod
    def classify(cls, text: Optional[str]) -> str:
        """
        启发式复杂度分类：
          - HIGH / MEDIUM / LOW（由 configs/routing_policy.yaml 的 complexity_rules 驱动）
        """
        tier, _ = cls.classify_with_rule(text)
        return tier
