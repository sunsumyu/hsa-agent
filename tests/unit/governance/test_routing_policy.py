"""Unit tests for unified declarative routing policy engine and rollback."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from app.core.governance.artifact_versions import ArtifactVersionRegistry
from app.infra.complexity_classifier import ComplexityClassifier
from app.infra.routing_policy import (
    RoutingPolicy,
    RoutingPolicyEngine,
    RoutingPolicyValidationError,
    get_routing_policy,
)


def test_real_routing_policy_loads_and_validates():
    policy = get_routing_policy()
    assert "tier-1-chat" in policy.pools
    assert "planner_heavy" in policy.roles
    assert len(policy.complexity_rules) >= 3
    assert len(policy.routing_rules) >= 5
    rule = policy.resolve_rule("planner_heavy", "HIGH")
    assert rule is not None
    assert rule.rule_id == "role.planner_heavy.high"
    assert rule.preferred_endpoint == "ppio-premium"


def test_complexity_classifier_returns_tier_and_rule_id():
    tier, rid = ComplexityClassifier.classify_with_rule("分析跨机构团伙欺诈环")
    assert tier == "HIGH"
    assert rid == "complexity.high.signals"

    tier_len, rid_len = ComplexityClassifier.classify_with_rule("测" * 205)
    assert tier_len == "HIGH"
    assert rid_len == "complexity.high.length"

    tier_low, rid_low = ComplexityClassifier.classify_with_rule("查一下总数")
    assert tier_low == "LOW"
    assert rid_low == "complexity.low.signals"

    tier_med, rid_med = ComplexityClassifier.classify_with_rule("帮我评估这个病例的合理性")
    assert tier_med == "MEDIUM"
    assert rid_med == "complexity.medium.default"


def test_invalid_routing_policy_rejected_fail_closed(tmp_path: Path):
    base = {
        "version": "1.0",
        "pools": {
            "p1": {
                "display_name": "P1",
                "endpoints": [
                    {
                        "id": "ep1",
                        "provider": "anthropic",
                        "model_name": "m1",
                        "api_key_env": "KEY",
                    }
                ],
            }
        },
        "roles": {"r1": {"pool": "p1"}},
        "routing_rules": [{"rule_id": "rule.1", "role": "r1", "pool": "p1"}],
    }
    policy_file = tmp_path / "routing_policy.yaml"
    policy_file.write_text(yaml.safe_dump(base, allow_unicode=True), encoding="utf-8")
    engine = RoutingPolicyEngine(policy_file)
    assert engine.get_policy().version == "1.0"

    # Duplicate rule_id
    bad_dup = dict(base)
    bad_dup["routing_rules"] = [
        {"rule_id": "dup", "role": "r1", "pool": "p1"},
        {"rule_id": "dup", "role": "*", "pool": "p1"},
    ]
    bad_file = tmp_path / "bad_dup.yaml"
    bad_file.write_text(yaml.safe_dump(bad_dup, allow_unicode=True), encoding="utf-8")
    with pytest.raises(RoutingPolicyValidationError, match="Duplicate rule_id"):
        engine.reload(bad_file)
    assert engine.get_policy().version == "1.0"

    # Unknown pool reference
    bad_pool = dict(base)
    bad_pool["routing_rules"] = [{"rule_id": "rule.x", "role": "r1", "pool": "missing"}]
    bad_pool_file = tmp_path / "bad_pool.yaml"
    bad_pool_file.write_text(yaml.safe_dump(bad_pool, allow_unicode=True), encoding="utf-8")
    with pytest.raises(RoutingPolicyValidationError, match="unknown pool"):
        engine.reload(bad_pool_file)
    assert engine.get_policy().version == "1.0"


def test_routing_policy_artifact_snapshot_and_rollback(tmp_path: Path):
    policy_file = tmp_path / "routing_policy.yaml"
    v1_doc = {
        "version": "1.0",
        "admin_allowlist": ["ep1"],
        "pools": {
            "p1": {
                "display_name": "P1",
                "endpoints": [
                    {
                        "id": "ep1",
                        "provider": "anthropic",
                        "model_name": "m1",
                        "api_key_env": "KEY",
                    }
                ],
            }
        },
        "roles": {},
        "routing_rules": [],
    }
    v1_yaml = yaml.safe_dump(v1_doc, allow_unicode=True)
    policy_file.write_text(v1_yaml, encoding="utf-8")
    engine = RoutingPolicyEngine(policy_file)

    registry = ArtifactVersionRegistry(
        snapshot_dir=tmp_path / "snaps",
        db_path=tmp_path / "snaps.db",
    )
    rec = registry.save_snapshot("routing_policy", "default", v1_yaml, created_by="admin", reason="v1")

    v2_doc = dict(v1_doc, version="2.0", admin_allowlist=[])
    policy_file.write_text(yaml.safe_dump(v2_doc, allow_unicode=True), encoding="utf-8")
    engine.reload(policy_file)
    assert engine.get_policy().version == "2.0"

    restored = registry.rollback_routing_policy(rec.version_id, policy_file, engine)
    assert restored.version == "1.0"
    assert restored.is_model_admin_allowed("ep1") is True
    assert restored.is_model_admin_allowed("ep2") is False
    assert isinstance(restored, RoutingPolicy)
