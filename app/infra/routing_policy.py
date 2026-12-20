"""Unified declarative routing policy engine (policy-as-data) with startup validation.

Consolidates model pools, role route bindings, heuristic complexity rules,
capability tags, cost/health weights, and admin allowlist into
`configs/routing_policy.yaml` with atomic fail-closed reload.
"""

from __future__ import annotations

import logging
import threading
from pathlib import Path
from typing import Any, Dict, FrozenSet, List, Literal, Optional, Tuple

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

logger = logging.getLogger(__name__)

_DEFAULT_ROUTING_POLICY_PATH = Path("configs/routing_policy.yaml")


class RoutingPolicyValidationError(ValueError):
    """Raised when routing policy YAML fails schema or cross-reference validation."""


class EndpointSpec(BaseModel):
    """Immutable endpoint specification inside a pool."""

    model_config = ConfigDict(frozen=True, extra="allow")

    id: str
    family: Optional[str] = None
    platform: Optional[str] = None
    provider: str
    model_name: str
    api_key_env: str
    base_url_env: Optional[str] = None
    weight: int = 50
    daily_quota: int = 10000000
    rpd_limit: int = 1500
    rpm_limit: int = 60
    tpm_limit: int = 100000
    input_cost_1k: float = 0.0
    output_cost_1k: float = 0.0
    temperature: float = 0.3
    disable_thinking: bool = False
    min_max_tokens: Optional[int] = None
    thinking_budget_tokens: Optional[int] = None
    display_name: Optional[str] = None


class PoolSpec(BaseModel):
    """Immutable model pool specification."""

    model_config = ConfigDict(frozen=True)

    display_name: str
    tools_support: bool = True
    fallback_pool: Optional[str] = None
    endpoints: Tuple[EndpointSpec, ...] = ()


class RoleRouteSpec(BaseModel):
    """Immutable role binding and token budget specification."""

    model_config = ConfigDict(frozen=True)

    pool: str
    preferred_endpoint: Optional[str] = None
    max_input_tokens: int = 4000
    max_output_tokens: int = 2000


class ComplexityRule(BaseModel):
    """Ordered heuristic rule mapping input text to complexity tier."""

    model_config = ConfigDict(frozen=True)

    rule_id: str
    tier: str
    keywords: Tuple[str, ...] = ()
    case_insensitive_keywords: Tuple[str, ...] = ()
    min_length: Optional[int] = None
    max_length: Optional[int] = None


class EffortLevelSpec(BaseModel):
    """Preset tuning knobs for standard / high / max effort levels."""

    model_config = ConfigDict(frozen=True)

    health_weight: float = Field(default=0.5, ge=0.0)
    capability_weight: float = Field(default=0.3, ge=0.0)
    cost_weight: float = Field(default=0.2, ge=0.0)
    workflow_pattern: Literal["single_model", "cascade"] = "cascade"
    sticky_history_token_threshold: int = Field(default=8000, ge=0)
    allow_upgrade_on_high: bool = True
    workflow_pattern: Optional[Literal["single_model", "cascade"]] = None


class RoutingRule(BaseModel):
    """Decision-table rule mapping (role, complexity) to pool & ranker weights."""

    model_config = ConfigDict(frozen=True)

    rule_id: str
    role: str = "*"
    complexity: str = "*"
    pool: str
    preferred_endpoint: Optional[str] = None
    required_capabilities: Tuple[str, ...] = ()
    health_weight: float = Field(default=0.5, ge=0.0)
    capability_weight: float = Field(default=0.3, ge=0.0)
    cost_weight: float = Field(default=0.2, ge=0.0)
    workflow_pattern: Literal["single_model", "cascade"] = "cascade"


class SkipEvent(BaseModel):
    """Structured reason explaining why a candidate endpoint was skipped."""

    model_config = ConfigDict(frozen=True)

    model_id: str
    reason: str
    rule_id: str = ""


class RoutingDecision(BaseModel):
    """Observable outcome of a routing decision."""

    model_config = ConfigDict(frozen=True)

    endpoint_id: str
    pool_id: str
    rule_id: str = ""
    fallback_used: bool = False
    fallback_reason: str = ""
    skip_events: Tuple[SkipEvent, ...] = ()


class RoutingPolicy(BaseModel):
    """Single source of truth for model pools, roles, complexity, and routing rules."""

    model_config = ConfigDict(frozen=True)

    version: str = "1.0"
    default_effort_level: str = "high"
    effort_levels: Dict[str, EffortLevelSpec] = Field(default_factory=dict)
    admin_allowlist: FrozenSet[str] = Field(default_factory=frozenset)
    model_capabilities: Dict[str, FrozenSet[str]] = Field(default_factory=dict)
    complexity_rules: Tuple[ComplexityRule, ...] = ()
    routing_rules: Tuple[RoutingRule, ...] = ()
    roles: Dict[str, RoleRouteSpec] = Field(default_factory=dict)
    pools: Dict[str, PoolSpec] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _validate_references(self) -> "RoutingPolicy":
        all_rule_ids: List[str] = [r.rule_id for r in self.complexity_rules] + [
            r.rule_id for r in self.routing_rules
        ]
        seen: set[str] = set()
        dupes: set[str] = set()
        for rid in all_rule_ids:
            if rid in seen:
                dupes.add(rid)
            seen.add(rid)
        if dupes:
            raise ValueError(f"Duplicate rule_id(s): {sorted(dupes)}")

        pool_names = set(self.pools.keys())
        endpoint_ids: set[str] = set()
        for pool_name, pool in self.pools.items():
            if pool.fallback_pool and pool.fallback_pool not in pool_names:
                raise ValueError(
                    f"Pool '{pool_name}' references unknown fallback_pool '{pool.fallback_pool}'"
                )
            for ep in pool.endpoints:
                endpoint_ids.add(ep.id)

        for role_name, role_spec in self.roles.items():
            if role_spec.pool not in pool_names:
                raise ValueError(f"Role '{role_name}' references unknown pool '{role_spec.pool}'")
            if role_spec.preferred_endpoint and role_spec.preferred_endpoint not in endpoint_ids:
                raise ValueError(
                    f"Role '{role_name}' references unknown preferred_endpoint '{role_spec.preferred_endpoint}'"
                )

        for rule in self.routing_rules:
            if rule.pool not in pool_names:
                raise ValueError(f"Routing rule '{rule.rule_id}' references unknown pool '{rule.pool}'")
            if rule.preferred_endpoint and rule.preferred_endpoint not in endpoint_ids:
                raise ValueError(
                    f"Routing rule '{rule.rule_id}' references unknown preferred_endpoint '{rule.preferred_endpoint}'"
                )
        if self.effort_levels and self.default_effort_level not in self.effort_levels:
            raise ValueError(
                f"default_effort_level '{self.default_effort_level}' not defined in effort_levels "
                f"({sorted(self.effort_levels.keys())})"
            )
        return self

    def classify_with_rule(self, text: Optional[str]) -> Tuple[str, str]:
        """Classify input text complexity and return (tier, rule_id)."""
        if not text:
            return "MEDIUM", "complexity.medium.default"
        t_lower = text.lower()
        text_len = len(text)
        for rule in self.complexity_rules:
            has_kw = bool(rule.keywords or rule.case_insensitive_keywords)
            has_len = rule.min_length is not None or rule.max_length is not None
            if not has_kw and not has_len:
                return rule.tier, rule.rule_id

            kw_match = False
            if has_kw:
                kw_match = any(k in text for k in rule.keywords) or any(
                    k.lower() in t_lower for k in rule.case_insensitive_keywords
                )
            min_ok = rule.min_length is None or text_len >= rule.min_length
            max_ok = rule.max_length is None or text_len <= rule.max_length

            if has_kw and has_len:
                if kw_match and min_ok and max_ok:
                    return rule.tier, rule.rule_id
            elif has_kw and kw_match:
                return rule.tier, rule.rule_id
            elif has_len and min_ok and max_ok:
                return rule.tier, rule.rule_id
        return "MEDIUM", "complexity.medium.default"

    def resolve_effort_level(self, effort_level: Optional[str] = None) -> Optional[EffortLevelSpec]:
        """Return EffortLevelSpec for requested name, falling back to default_effort_level."""
        if not self.effort_levels:
            return None
        key = (effort_level or self.default_effort_level).strip().lower()
        return self.effort_levels.get(key) or self.effort_levels.get(self.default_effort_level)

    def resolve_rule(
        self,
        role: str,
        complexity: str = "MEDIUM",
        effort_level: Optional[str] = None,
    ) -> Optional[RoutingRule]:
        """Resolve most specific routing rule for (role, complexity) and apply effort weights."""
        comp = (complexity or "MEDIUM").upper()
        best: Optional[RoutingRule] = None
        best_rank = -1
        for rule in self.routing_rules:
            role_match = rule.role == role
            role_wild = rule.role == "*"
            comp_match = rule.complexity.upper() == comp
            comp_wild = rule.complexity == "*"
            if not (role_match or role_wild) or not (comp_match or comp_wild):
                continue
            rank = (2 if role_match else 0) + (1 if comp_match else 0)
            if rank > best_rank:
                best = rule
                best_rank = rank
        if best is None or effort_level is None:
            return best
        preset = self.resolve_effort_level(effort_level)
        if preset is None:
            return best
        updates: Dict[str, Any] = {
            "health_weight": preset.health_weight,
            "capability_weight": preset.capability_weight,
            "cost_weight": preset.cost_weight,
        }
        if preset.workflow_pattern is not None:
            updates["workflow_pattern"] = preset.workflow_pattern
        return best.model_copy(update=updates)

    def resolve_workflow_pattern(
        self,
        role: str,
        complexity: str = "MEDIUM",
        effort_level: Optional[str] = None,
    ) -> Literal["single_model", "cascade"]:
        """Resolve effective workflow pattern ('single_model' or 'cascade') for a turn."""
        rule = self.resolve_rule(role, complexity=complexity, effort_level=effort_level)
        if rule is None:
            return "cascade"
        return rule.workflow_pattern

    def is_model_admin_allowed(self, endpoint_id: str, model_name: str = "") -> bool:
        """Check global admin allowlist; empty allowlist means all enabled endpoints allowed."""
        if not self.admin_allowlist:
            return True
        return endpoint_id in self.admin_allowlist or (bool(model_name) and model_name in self.admin_allowlist)

    def get_capabilities(self, endpoint_id: str) -> FrozenSet[str]:
        """Return declared capability tags for an endpoint."""
        return self.model_capabilities.get(endpoint_id, frozenset())

    def to_raw_pools_dict(self) -> Dict[str, Any]:
        """Export pools in legacy JSON-compatible structure."""
        return {
            pool_id: pool.model_dump(mode="python")
            for pool_id, pool in self.pools.items()
        }

    def to_raw_roles_dict(self) -> Dict[str, Any]:
        """Export roles in legacy JSON-compatible structure."""
        return {
            role_id: role.model_dump(mode="python")
            for role_id, role in self.roles.items()
        }


class RoutingPolicyEngine:
    """Thread-safe holder for the active RoutingPolicy with atomic fail-closed reload."""

    def __init__(self, policy_path: Optional[Path] = None) -> None:
        self._path = Path(policy_path or _DEFAULT_ROUTING_POLICY_PATH)
        self._lock = threading.RLock()
        self._policy: RoutingPolicy = self._load_and_validate(self._path)

    @property
    def path(self) -> Path:
        return self._path

    def get_policy(self) -> RoutingPolicy:
        with self._lock:
            return self._policy

    def reload(self, new_path: Optional[Path] = None) -> RoutingPolicy:
        target = Path(new_path or self._path)
        validated = self._load_and_validate(target)
        with self._lock:
            self._path = target
            self._policy = validated
        logger.info("Reloaded routing policy from %s (%d pools, %d rules)", target, len(validated.pools), len(validated.routing_rules))
        return validated

    @staticmethod
    def _load_and_validate(path: Path) -> RoutingPolicy:
        if not path.exists():
            raise RoutingPolicyValidationError(f"Routing policy file not found: {path}")
        try:
            raw = yaml.safe_load(path.read_text(encoding="utf-8-sig"))
        except Exception as exc:
            raise RoutingPolicyValidationError(f"Failed to parse YAML {path}: {exc}") from exc
        if not isinstance(raw, dict):
            raise RoutingPolicyValidationError(f"Routing policy root must be a mapping: {path}")
        try:
            return RoutingPolicy.model_validate(raw)
        except Exception as exc:
            raise RoutingPolicyValidationError(f"Invalid routing policy in {path}: {exc}") from exc


_global_lock = threading.Lock()
_global_engine: Optional[RoutingPolicyEngine] = None


def get_routing_policy_engine() -> RoutingPolicyEngine:
    global _global_engine
    if _global_engine is None:
        with _global_lock:
            if _global_engine is None:
                _global_engine = RoutingPolicyEngine()
    return _global_engine


def get_routing_policy() -> RoutingPolicy:
    return get_routing_policy_engine().get_policy()


def reset_routing_policy_engine(policy_path: Optional[Path] = None) -> RoutingPolicyEngine:
    global _global_engine
    with _global_lock:
        _global_engine = RoutingPolicyEngine(policy_path)
        return _global_engine
