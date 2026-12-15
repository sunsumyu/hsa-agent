# tests/unit/governance/test_policy_engine.py
from pathlib import Path
import pytest
from pydantic import ValidationError

from app.core.governance.policy_engine import PolicyEngine, PolicyValidationError


def test_load_valid_policy_and_reject_conflicting_routes(tmp_path: Path):
    valid_yaml = tmp_path / "policy.yaml"
    valid_yaml.write_text(
        """
version: "1.0"
auth:
  jwt_algorithm: "HS256"
  require_jwt: false
  allow_loopback_dev: true
roles:
  junior:
    read_scope: ["schema"]
    write_scope: ["audit_notes"]
    allowed_tools: ["list_tables"]
  senior:
    read_scope: ["schema", "clickhouse_readonly"]
    write_scope: ["audit_notes"]
    allowed_tools: ["list_tables", "execute_audit_sql"]
  admin:
    read_scope: ["*"]
    write_scope: ["*"]
    allowed_tools: ["*"]
sql:
  allowed_tables: ["dwd_settlement"]
  enforce_tenant_isolation: true
egress:
  user_plane_routes:
    - ["POST", "/agent/chat"]
  ops_plane_routes:
    - ["POST", "/api/prompts/rollback"]
""",
        encoding="utf-8",
    )
    engine = PolicyEngine(valid_yaml)
    assert engine.policy.roles["junior"].allowed_tools == frozenset({"list_tables"})

    with pytest.raises(ValidationError):
        engine.policy.version = "2.0"  # type: ignore[misc]

    bad_yaml = tmp_path / "bad.yaml"
    bad_yaml.write_text(
        """
version: "1.0"
roles:
  junior: {read_scope: [], write_scope: [], allowed_tools: []}
egress:
  user_plane_routes: [["POST", "/agent/chat"]]
  ops_plane_routes: [["POST", "/agent/chat"]]
""",
        encoding="utf-8",
    )
    with pytest.raises(PolicyValidationError):
        engine.reload(bad_yaml)
    assert engine.policy.egress.user_plane_routes == (("POST", "/agent/chat"),)


def test_default_governance_policy_yaml_loads_cleanly():
    engine = PolicyEngine()
    policy = engine.policy
    assert policy.version == "1.0"
    assert {"junior", "senior", "admin"}.issubset(policy.roles.keys())
    assert "execute_audit_sql" not in policy.roles["junior"].allowed_tools
    assert "execute_audit_sql" in policy.roles["senior"].allowed_tools
    assert "*" in policy.roles["admin"].allowed_tools
    assert ("POST", "/agent/chat") in policy.egress.user_plane_routes
    assert ("POST", "/api/governance/policy/reload") in policy.egress.ops_plane_routes


def test_human_gates_loaded_from_default_policy():
    policy = PolicyEngine().policy
    rule_ids = {r.action_id for r in policy.human_gates.rules}
    assert {"hsa_high_risk_audit", "legal_missing_evidence", "prompt_rollback", "memory_forget", "session_cleanup_or_delete"} <= rule_ids


def test_audit_policy_loaded_from_default_yaml():
    policy = PolicyEngine().policy
    assert policy.audit.enabled is True
    assert policy.audit.retention_days == 180
    assert ("GET", "/api/audit/replay") in policy.egress.ops_plane_routes
    assert ("GET", "/api/audit/verify") in policy.egress.ops_plane_routes


def test_circuit_breaker_and_artifact_versioning_policy_loaded():
    policy = PolicyEngine().policy
    assert policy.circuit_breaker.enabled is True
    assert policy.circuit_breaker.window_min == 5
    assert policy.circuit_breaker.error_rate == 0.2
    assert policy.circuit_breaker.min_samples == 10
    assert policy.artifact_versioning.max_versions_per_artifact == 30
    assert "artifact_rollback" in {r.action_id for r in policy.human_gates.rules}
    assert ("POST", "/api/governance/circuit-breaker/reset") in policy.egress.ops_plane_routes
    assert ("GET", "/api/governance/artifacts/{artifact_type}/{artifact_id}/versions") in policy.egress.ops_plane_routes
    assert ("POST", "/api/governance/artifacts/rollback") in policy.egress.ops_plane_routes
