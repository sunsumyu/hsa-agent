"""Tests for GovernancePolicy route syncing, RouteGuard principal context, and reload API."""

from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.egress.route_guard import register_plane_guard
from app.api.routes.governance import router as governance_router
from app.core.context.context import principal_context, tenant_context, user_context
from app.core.governance.policy_engine import get_policy_engine


def test_reload_requires_admin(monkeypatch):
    monkeypatch.setenv("ARGUS_ADMIN_TOKEN", "secret-admin")
    monkeypatch.delenv("ARGUS_JWT_SECRET", raising=False)
    app = FastAPI()
    register_plane_guard(app)
    app.include_router(governance_router)
    client = TestClient(app)

    r_denied = client.post("/api/governance/policy/reload")
    assert r_denied.status_code == 403

    r_ok = client.post("/api/governance/policy/reload", headers={"X-Argus-Admin-Token": "secret-admin"})
    assert r_ok.status_code == 200
    assert r_ok.json()["ok"] is True


def test_route_guard_binds_principal_and_enforces_require_jwt(monkeypatch, tmp_path: Path):
    yaml_file = tmp_path / "policy.yaml"
    yaml_file.write_text(
        """
version: "1.1"
auth:
  jwt_algorithm: "HS256"
  require_jwt: true
  allow_loopback_dev: false
roles:
  junior:
    read_scope: ["schema"]
    write_scope: []
    allowed_tools: []
  admin:
    read_scope: ["*"]
    write_scope: ["*"]
    allowed_tools: ["*"]
egress:
  user_plane_routes:
    - ["GET", "/agent/models"]
  ops_plane_routes:
    - ["POST", "/api/governance/policy/reload"]
""",
        encoding="utf-8",
    )
    engine = get_policy_engine()
    engine.reload(yaml_file)
    try:
        monkeypatch.setenv("ARGUS_JWT_SECRET", "unit-test-secret-key-32bytes-min!!")
        monkeypatch.delenv("ARGUS_ADMIN_TOKEN", raising=False)

        app = FastAPI()
        register_plane_guard(app)

        observed = {}

        @app.get("/agent/models")
        async def list_models():
            p = principal_context.get()
            observed["principal"] = p
            observed["user"] = user_context.get()
            observed["tenant"] = tenant_context.get()
            return {"ok": True}

        client = TestClient(app)

        # Anonymous request on USER_PLANE when require_jwt=True -> 401
        r_unauth = client.get("/agent/models")
        assert r_unauth.status_code == 401

        # Valid JWT -> 200 and contextvars bound during request, reset after
        import jwt

        token = jwt.encode(
            {"sub": "alice", "role": "junior", "tenant_id": "tenant_42"},
            "unit-test-secret-key-32bytes-min!!",
            algorithm="HS256",
        )
        r_ok = client.get("/agent/models", headers={"Authorization": f"Bearer {token}"})
        assert r_ok.status_code == 200
        assert observed["principal"].user_id == "alice"
        assert observed["principal"].tenant_id == "tenant_42"
        assert observed["user"] == "alice"
        assert observed["tenant"] == "tenant_42"
        assert principal_context.get() is None
        assert user_context.get() is None
        assert tenant_context.get() is None
    finally:
        engine.reload(Path("configs/governance_policy.yaml"))
