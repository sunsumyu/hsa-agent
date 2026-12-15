"""Unit tests for Task 4: SQL circuit breaker wiring and governance ops endpoints."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.egress.route_guard import register_plane_guard
from app.api.routes import governance as governance_route
from app.core.governance.artifact_versions import ArtifactVersionRegistry
from app.core.governance.audit_trail import AuditTrail
from app.core.governance.circuit_breaker import (
    ChannelCircuitOpenError,
    CircuitBreakerRegistry,
    CircuitState,
)
from app.core.governance.policy_engine import CircuitBreakerPolicy, PolicyEngine
from app.skills.security import SecurityViolationError
from domains.hsa.skills.sql import sql_security_gateway as gw_mod


def _minimal_policy_yaml(version: str = "1.0") -> str:
    payload = {
        "version": version,
        "auth": {
            "jwt_algorithm": "HS256",
            "require_jwt": False,
            "allow_loopback_dev": True,
        },
        "roles": {
            "junior": {"read_scope": ["schema"], "write_scope": [], "allowed_tools": []},
            "admin": {"read_scope": ["*"], "write_scope": ["*"], "allowed_tools": ["*"]},
        },
        "egress": {
            "user_plane_routes": [["POST", "/agent/chat"]],
            "ops_plane_routes": [
                ["POST", "/api/governance/policy/reload"],
                ["POST", "/api/governance/circuit-breaker/reset"],
                ["GET", "/api/governance/artifacts/{artifact_type}/{artifact_id}/versions"],
                ["POST", "/api/governance/artifacts/rollback"],
            ],
        },
        "human_gates": {
            "default_ttl_seconds": 300,
            "rules": [
                {
                    "action_id": "artifact_rollback",
                    "target_type": "http_api",
                    "min_role": "admin",
                    "ttl_seconds": 120,
                    "routes": [["POST", "/api/governance/artifacts/rollback"]],
                }
            ],
        },
    }
    return yaml.safe_dump(payload, sort_keys=False, allow_unicode=True)


def _make_admin_client(monkeypatch) -> TestClient:
    monkeypatch.setenv("ARGUS_ADMIN_TOKEN", "secret-admin")
    monkeypatch.delenv("ARGUS_JWT_SECRET", raising=False)
    app = FastAPI()
    register_plane_guard(app)
    app.include_router(governance_route.router)
    return TestClient(app)


@pytest.mark.asyncio
async def test_sql_gateway_circuit_breaker_ignores_security_violation_and_trips_on_infra_error(
    monkeypatch,
) -> None:
    policy = CircuitBreakerPolicy(
        enabled=True,
        window_min=5,
        error_rate=0.2,
        min_samples=3,
        cooldown_seconds=60,
        half_open_max_probes=1,
    )
    registry = CircuitBreakerRegistry(policy=policy)
    monkeypatch.setattr(
        "app.core.governance.circuit_breaker.get_circuit_breakers",
        lambda: registry,
    )

    gateway = gw_mod.HSASQLSecurityGateway()

    async def raise_security(_sql: str):
        raise SecurityViolationError("blocked sql")

    # SecurityViolationError must NOT count toward clickhouse_sql breaker
    for _ in range(5):
        with pytest.raises(SecurityViolationError):
            await gateway.execute_with_auto_heal(raise_security, "SELECT 1")

    snap_after_sec = registry.get("clickhouse_sql").snapshot()
    assert snap_after_sec["state"] == CircuitState.CLOSED.value
    assert snap_after_sec["total"] == 0
    assert snap_after_sec["errors"] == 0

    # Infrastructure errors (ConnectionError / TimeoutError) DO record failures and trip OPEN
    async def raise_conn(_sql: str):
        raise ConnectionError("clickhouse down")

    for _ in range(3):
        with pytest.raises(ConnectionError):
            await gateway.execute_with_auto_heal(raise_conn, "SELECT 1")

    assert registry.get("clickhouse_sql").state == CircuitState.OPEN

    async def ok_query(_sql: str):
        return [{"cnt": 1}]

    with pytest.raises(ChannelCircuitOpenError):
        await gateway.execute_with_auto_heal(ok_query, "SELECT 1")


def test_circuit_breaker_reset_endpoint_is_admin_only_and_resets_channel(monkeypatch) -> None:
    policy = CircuitBreakerPolicy(
        enabled=True,
        window_min=5,
        error_rate=0.2,
        min_samples=2,
        cooldown_seconds=60,
        half_open_max_probes=1,
    )
    registry = CircuitBreakerRegistry(policy=policy)
    registry.record_failure("clickhouse_sql")
    registry.record_failure("clickhouse_sql")
    assert registry.get("clickhouse_sql").state == CircuitState.OPEN

    monkeypatch.setattr(governance_route, "get_circuit_breakers", lambda: registry, raising=False)
    client = _make_admin_client(monkeypatch)

    # Non-admin denied
    r_denied = client.post("/api/governance/circuit-breaker/reset", json={"channel": "clickhouse_sql"})
    assert r_denied.status_code == 403
    assert registry.get("clickhouse_sql").state == CircuitState.OPEN

    # Admin succeeds and resets channel to CLOSED
    r_ok = client.post(
        "/api/governance/circuit-breaker/reset",
        json={"channel": "clickhouse_sql"},
        headers={"X-Argus-Admin-Token": "secret-admin"},
    )
    assert r_ok.status_code == 200
    body = r_ok.json()
    assert body["ok"] is True
    assert body["channel"] == "clickhouse_sql"
    assert body["state"] == CircuitState.CLOSED.value
    assert registry.get("clickhouse_sql").state == CircuitState.CLOSED


def test_list_artifact_versions_endpoint(monkeypatch, tmp_path: Path) -> None:
    artifact_registry = ArtifactVersionRegistry(snapshot_dir=tmp_path / "snapshots")
    v1 = artifact_registry.save_snapshot("prompt", "sql_gen", "v1 prompt", "admin", "init")
    v2 = artifact_registry.save_snapshot("prompt", "sql_gen", "v2 prompt", "admin", "update")

    monkeypatch.setattr(governance_route, "get_artifact_registry", lambda: artifact_registry, raising=False)
    client = _make_admin_client(monkeypatch)

    resp = client.get(
        "/api/governance/artifacts/prompt/sql_gen/versions",
        headers={"X-Argus-Admin-Token": "secret-admin"},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is True
    assert data["count"] == 2
    assert [item["version_id"] for item in data["versions"]] == [v2.version_id, v1.version_id]


def test_artifact_rollback_requires_human_confirm_verifies_sha256_and_audits(
    monkeypatch, tmp_path: Path
) -> None:
    policy_path = tmp_path / "governance_policy.yaml"
    policy_path.write_text(_minimal_policy_yaml("1.0"), encoding="utf-8")
    engine = PolicyEngine(policy_path)
    artifact_registry = ArtifactVersionRegistry(snapshot_dir=tmp_path / "snapshots")
    audit_trail = AuditTrail(db_path=tmp_path / "audit.db")

    v1 = artifact_registry.save_snapshot(
        "governance_policy",
        "default",
        _minimal_policy_yaml("1.0"),
        "admin",
        "baseline",
    )
    policy_path.write_text(_minimal_policy_yaml("2.0"), encoding="utf-8")
    engine.reload(policy_path)
    assert engine.policy.version == "2.0"

    monkeypatch.setattr(governance_route, "get_policy_engine", lambda: engine)
    monkeypatch.setattr(governance_route, "get_artifact_registry", lambda: artifact_registry, raising=False)
    monkeypatch.setattr(governance_route, "get_audit_trail", lambda: audit_trail)
    monkeypatch.setattr(governance_route, "sync_governance_egress_routes", lambda: None)
    monkeypatch.setattr(governance_route, "sync_domain_egress_policies", lambda: None)

    client = _make_admin_client(monkeypatch)
    headers = {"X-Argus-Admin-Token": "secret-admin"}
    payload = {
        "artifact_type": "governance_policy",
        "artifact_id": "default",
        "target_version": v1.version_id,
        "reason": "revert_bad_policy",
    }

    # Step 1: without X-Confirm-Token -> 202 confirmation challenge
    r_202 = client.post("/api/governance/artifacts/rollback", json=payload, headers=headers)
    assert r_202.status_code == 202
    detail = r_202.json()["detail"]
    assert detail["requires_confirmation"] is True
    assert detail["action_id"] == "artifact_rollback"
    confirm_token = detail["confirm_token"]
    assert engine.policy.version == "2.0"

    # Step 2: with X-Confirm-Token -> 200 and rolls back + records AuditTrail
    r_200 = client.post(
        "/api/governance/artifacts/rollback",
        json=payload,
        headers={**headers, "X-Confirm-Token": confirm_token},
    )
    assert r_200.status_code == 200
    assert r_200.json()["ok"] is True
    assert engine.policy.version == "1.0"

    audit_trail.flush()
    rows = audit_trail._conn.execute(
        "SELECT action, outcome FROM audit_entries WHERE action = 'artifact_rollback' ORDER BY seq ASC"
    ).fetchall()
    assert len(rows) >= 1
    assert rows[0][1] == "ok"

    # Step 3: tampered snapshot -> 409 ArtifactIntegrityError
    tamper_rec = artifact_registry.save_snapshot(
        "prompt", "broken_prompt", "original text", "admin", "test"
    )
    snap_file = Path(tamper_rec.snapshot_path)
    snap_file.write_text(snap_file.read_text(encoding="utf-8") + " ", encoding="utf-8")

    tamper_payload = {
        "artifact_type": "prompt",
        "artifact_id": "broken_prompt",
        "target_version": tamper_rec.version_id,
        "reason": "test_integrity",
    }
    r_tamper_202 = client.post("/api/governance/artifacts/rollback", json=tamper_payload, headers=headers)
    assert r_tamper_202.status_code == 202
    tamper_token = r_tamper_202.json()["detail"]["confirm_token"]

    r_409 = client.post(
        "/api/governance/artifacts/rollback",
        json=tamper_payload,
        headers={**headers, "X-Confirm-Token": tamper_token},
    )
    assert r_409.status_code == 409


def test_policy_reload_saves_snapshot_in_artifact_registry(monkeypatch, tmp_path: Path) -> None:
    policy_path = tmp_path / "governance_policy.yaml"
    policy_path.write_text(_minimal_policy_yaml("1.5"), encoding="utf-8")
    engine = PolicyEngine(policy_path)
    artifact_registry = ArtifactVersionRegistry(snapshot_dir=tmp_path / "snapshots")

    monkeypatch.setattr(governance_route, "get_policy_engine", lambda: engine)
    monkeypatch.setattr(governance_route, "get_artifact_registry", lambda: artifact_registry, raising=False)
    monkeypatch.setattr(governance_route, "sync_governance_egress_routes", lambda: None)
    monkeypatch.setattr(governance_route, "sync_domain_egress_policies", lambda: None)

    client = _make_admin_client(monkeypatch)
    resp = client.post(
        "/api/governance/policy/reload",
        headers={"X-Argus-Admin-Token": "secret-admin"},
    )
    assert resp.status_code == 200
    assert resp.json()["ok"] is True
    versions = artifact_registry.list_versions("governance_policy", "default")
    assert len(versions) == 1
    assert versions[0].reason == "policy_reload"
