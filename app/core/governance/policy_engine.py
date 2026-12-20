"""Unified declarative governance policy engine with atomic fail-closed reload."""

from __future__ import annotations

import os
import threading
from pathlib import Path
from typing import Any, Dict, FrozenSet, Optional, Tuple

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

_DEFAULT_POLICY_PATH = Path("configs/governance_policy.yaml")


class PolicyValidationError(ValueError):
    """Raised when governance policy YAML fails schema or invariant validation."""


class AuthPolicy(BaseModel):
    model_config = ConfigDict(frozen=True)
    jwt_algorithm: str = "HS256"
    require_jwt: bool = False
    allow_loopback_dev: bool = True


class RolePolicy(BaseModel):
    model_config = ConfigDict(frozen=True)
    read_scope: FrozenSet[str] = Field(default_factory=frozenset)
    write_scope: FrozenSet[str] = Field(default_factory=frozenset)
    allowed_tools: FrozenSet[str] = Field(default_factory=frozenset)
    allowed_models: FrozenSet[str] = Field(default_factory=lambda: frozenset({"*"}))


class SQLPolicy(BaseModel):
    model_config = ConfigDict(frozen=True)
    allowed_tables: FrozenSet[str] = Field(default_factory=frozenset)
    enforce_tenant_isolation: bool = True


class EgressPolicyConfig(BaseModel):
    model_config = ConfigDict(frozen=True)
    user_plane_routes: Tuple[Tuple[str, str], ...] = ()
    ops_plane_routes: Tuple[Tuple[str, str], ...] = ()

    @model_validator(mode="after")
    def _check_disjoint_routes(self) -> "EgressPolicyConfig":
        overlap = set(self.user_plane_routes) & set(self.ops_plane_routes)
        if overlap:
            raise ValueError(f"Routes cannot exist in both user_plane and ops_plane: {sorted(overlap)}")
        return self


class HumanGateRule(BaseModel):
    model_config = ConfigDict(frozen=True)
    action_id: str
    target_type: str = "http_api"
    min_role: str = "admin"
    ttl_seconds: int = 300
    routes: Tuple[Tuple[str, str], ...] = ()


class HumanGatesPolicy(BaseModel):
    model_config = ConfigDict(frozen=True)
    default_ttl_seconds: int = 300
    rules: Tuple[HumanGateRule, ...] = ()


class AuditPolicy(BaseModel):
    model_config = ConfigDict(frozen=True)
    enabled: bool = True
    retention_days: int = 180
    archive_dir: str = "data/history/audit_archive"
    summary_max_chars: int = 500
    capture_events: Tuple[str, ...] = (
        "auth_deny",
        "permission_deny",
        "sql_exec",
        "tool_call",
        "human_gate",
        "api_write",
    )


class CircuitBreakerPolicy(BaseModel):
    model_config = ConfigDict(frozen=True)
    enabled: bool = True
    window_min: int = 5
    error_rate: float = 0.2
    min_samples: int = 10
    cooldown_seconds: int = 60
    half_open_max_probes: int = 2
    channels: Dict[str, Dict[str, Any]] = Field(default_factory=dict)


class ArtifactVersioningPolicy(BaseModel):
    model_config = ConfigDict(frozen=True)
    max_versions_per_artifact: int = 30
    snapshot_dir: str = "data/history/artifact_snapshots"


class GovernancePolicy(BaseModel):
    model_config = ConfigDict(frozen=True)
    version: str = "1.0"
    auth: AuthPolicy = Field(default_factory=AuthPolicy)
    roles: Dict[str, RolePolicy]
    sql: SQLPolicy = Field(default_factory=SQLPolicy)
    egress: EgressPolicyConfig = Field(default_factory=EgressPolicyConfig)
    human_gates: HumanGatesPolicy = Field(default_factory=HumanGatesPolicy)
    audit: AuditPolicy = Field(default_factory=AuditPolicy)
    circuit_breaker: CircuitBreakerPolicy = Field(default_factory=CircuitBreakerPolicy)
    artifact_versioning: ArtifactVersioningPolicy = Field(default_factory=ArtifactVersioningPolicy)


def _is_production_env() -> bool:
    env = (os.getenv("ARGUS_ENV") or os.getenv("ENV") or "").strip().lower()
    return env in {"prod", "production"}


def validate_production_safety(policy: GovernancePolicy) -> None:
    """生产环境 Fail-Closed 认证底线：严禁弱认证配置上线或热重载生效。"""
    if not _is_production_env():
        return
    if not policy.auth.require_jwt:
        raise PolicyValidationError("Production policy requires auth.require_jwt=true")
    if policy.auth.allow_loopback_dev:
        raise PolicyValidationError("Production policy requires auth.allow_loopback_dev=false")


class PolicyEngine:
    """Thread-safe policy loader holding an immutable GovernancePolicy snapshot."""

    def __init__(self, path: Optional[Path] = None) -> None:
        self._path = Path(path or _DEFAULT_POLICY_PATH)
        self._lock = threading.Lock()
        self._policy = self.load_from_file(self._path)

    @property
    def policy(self) -> GovernancePolicy:
        return self._policy

    @staticmethod
    def load_from_file(path: Path) -> GovernancePolicy:
        try:
            raw = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
            policy = GovernancePolicy.model_validate(raw)
            validate_production_safety(policy)
            return policy
        except PolicyValidationError:
            raise
        except Exception as exc:
            raise PolicyValidationError(f"Invalid governance policy {path}: {exc}") from exc

    def reload(self, path: Optional[Path] = None) -> GovernancePolicy:
        target = Path(path or self._path)
        candidate = self.load_from_file(target)
        with self._lock:
            self._policy = candidate
            self._path = target
        return candidate


_ENGINE: Optional[PolicyEngine] = None
_ENGINE_LOCK = threading.Lock()


def get_policy_engine() -> PolicyEngine:
    global _ENGINE
    if _ENGINE is None:
        with _ENGINE_LOCK:
            if _ENGINE is None:
                _ENGINE = PolicyEngine()
    return _ENGINE


def get_governance_policy() -> GovernancePolicy:
    return get_policy_engine().policy
