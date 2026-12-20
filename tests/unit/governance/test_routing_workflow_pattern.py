"""Unit tests for workflow_pattern ('single_model' | 'cascade') resolution."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from app.infra.model_pool_router import ModelPoolRouter
from app.infra.routing_policy import RoutingPolicyEngine, RoutingPolicyValidationError


def test_real_policy_workflow_patterns():
    router = ModelPoolRouter()
    assert router.resolve_workflow_pattern("io_router") == "single_model"
    assert router.resolve_workflow_pattern("reporter") == "single_model"
    assert router.resolve_workflow_pattern("planner_light", {"configurable": {"complexity": "LOW"}}) == "single_model"

    assert router.resolve_workflow_pattern("planner_heavy", {"configurable": {"complexity": "HIGH"}}) == "cascade"
    assert router.resolve_workflow_pattern("coder") == "cascade"
    assert router.resolve_workflow_pattern("auditor") == "cascade"
    assert router.resolve_workflow_pattern("critic") == "cascade"
    assert router.resolve_workflow_pattern("judge") == "cascade"


def test_invalid_workflow_pattern_rejected_fail_closed(tmp_path: Path):
    doc = {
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
        "roles": {},
        "routing_rules": [
            {"rule_id": "bad.pattern", "role": "coder", "pool": "p1", "workflow_pattern": "swarm_chaos"}
        ],
    }
    bad_file = tmp_path / "bad_pattern.yaml"
    bad_file.write_text(yaml.safe_dump(doc), encoding="utf-8")
    with pytest.raises(RoutingPolicyValidationError, match="workflow_pattern"):
        RoutingPolicyEngine(bad_file)


def test_effort_level_can_override_workflow_pattern(tmp_path: Path):
    doc = {
        "version": "1.0",
        "default_effort_level": "high",
        "effort_levels": {
            "standard": {
                "health_weight": 0.4,
                "capability_weight": 0.1,
                "cost_weight": 0.5,
                "workflow_pattern": "single_model",
            },
            "high": {
                "health_weight": 0.5,
                "capability_weight": 0.3,
                "cost_weight": 0.2,
            },
        },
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
        "routing_rules": [
            {"rule_id": "r.coder", "role": "coder", "pool": "p1", "workflow_pattern": "cascade"}
        ],
    }
    f = tmp_path / "pattern_override.yaml"
    f.write_text(yaml.safe_dump(doc), encoding="utf-8")
    policy = RoutingPolicyEngine(f).get_policy()
    assert policy.resolve_workflow_pattern("coder", effort_level="high") == "cascade"
    assert policy.resolve_workflow_pattern("coder", effort_level="standard") == "single_model"
