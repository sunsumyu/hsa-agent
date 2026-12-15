"""Unit tests for dual-track Principal resolution (JWT / admin token / loopback dev)."""

from __future__ import annotations

import time
from types import SimpleNamespace

import jwt

from app.api.egress.audience import resolve_audience, resolve_principal
from app.api.egress.contracts import Audience
from app.core.governance.policy_engine import AuthPolicy


def _req(headers=None, host="127.0.0.1"):
    return SimpleNamespace(headers=headers or {}, client=SimpleNamespace(host=host))


def test_jwt_principal_and_forged_header_rejection(monkeypatch):
    secret = "unit-test-secret-key-32bytes-min!!"
    monkeypatch.setenv("ARGUS_JWT_SECRET", secret)
    monkeypatch.delenv("ARGUS_ADMIN_TOKEN", raising=False)

    admin_token = jwt.encode(
        {"sub": "u1", "role": "admin", "tenant_id": "t_3301"},
        secret,
        algorithm="HS256",
    )
    p = resolve_principal(_req(headers={"authorization": f"Bearer {admin_token}"}))
    assert p.user_id == "u1"
    assert p.role == "admin"
    assert p.tenant_id == "t_3301"
    assert p.audience is Audience.ADMIN
    assert p.auth_source == "jwt"
    assert resolve_audience(_req(headers={"authorization": f"Bearer {admin_token}"})) is Audience.ADMIN

    senior_token = jwt.encode(
        {"sub": "u2", "role": "senior", "tenant_id": "t_3302"},
        secret,
        algorithm="HS256",
    )
    p_senior = resolve_principal(_req(headers={"authorization": f"Bearer {senior_token}"}))
    assert p_senior.user_id == "u2"
    assert p_senior.role == "senior"
    assert p_senior.tenant_id == "t_3302"
    assert p_senior.audience is Audience.END_USER
    assert p_senior.auth_source == "jwt"

    # Bad signature / tampered JWT must fail-closed to END_USER even from loopback
    bad = resolve_principal(_req(headers={"authorization": "Bearer invalid.jwt.token", "x-user-role": "admin"}))
    assert bad.user_id == "anonymous"
    assert bad.role == "junior"
    assert bad.audience is Audience.END_USER
    assert bad.auth_source == "anonymous"
    assert resolve_audience(_req(headers={"x-user-role": "admin"})) is Audience.END_USER


def test_expired_jwt_fails_closed(monkeypatch):
    secret = "unit-test-secret-key-32bytes-min!!"
    monkeypatch.setenv("ARGUS_JWT_SECRET", secret)
    monkeypatch.delenv("ARGUS_ADMIN_TOKEN", raising=False)

    expired_token = jwt.encode(
        {"sub": "u1", "role": "admin", "tenant_id": "t_3301", "exp": int(time.time()) - 60},
        secret,
        algorithm="HS256",
    )
    p = resolve_principal(_req(headers={"authorization": f"Bearer {expired_token}"}))
    assert p.user_id == "anonymous"
    assert p.role == "junior"
    assert p.audience is Audience.END_USER
    assert p.auth_source == "anonymous"


def test_static_admin_token(monkeypatch):
    monkeypatch.delenv("ARGUS_JWT_SECRET", raising=False)
    monkeypatch.setenv("ARGUS_ADMIN_TOKEN", "static-secret-admin")

    ok = resolve_principal(_req(headers={"X-Argus-Admin-Token": "static-secret-admin"}, host="10.0.0.5"))
    assert ok.user_id == "admin"
    assert ok.role == "admin"
    assert ok.audience is Audience.ADMIN
    assert ok.auth_source == "admin_token"
    assert resolve_audience(_req(headers={"X-Argus-Admin-Token": "static-secret-admin"}, host="10.0.0.5")) is Audience.ADMIN

    # Missing or wrong token fails closed even from loopback
    denied = resolve_principal(_req(headers={"x-user-role": "admin"}, host="127.0.0.1"))
    assert denied.audience is Audience.END_USER
    assert denied.auth_source == "anonymous"


def test_loopback_dev_mode_and_proxy_rejection(monkeypatch):
    monkeypatch.delenv("ARGUS_JWT_SECRET", raising=False)
    monkeypatch.delenv("ARGUS_ADMIN_TOKEN", raising=False)

    dev = resolve_principal(_req(host="127.0.0.1"))
    assert dev.user_id == "loopback-dev"
    assert dev.role == "admin"
    assert dev.audience is Audience.ADMIN
    assert dev.auth_source == "loopback_dev"

    # Forged x-forwarded-for must reject loopback_dev
    proxied = resolve_principal(_req(headers={"x-forwarded-for": "127.0.0.1", "x-user-role": "admin"}, host="127.0.0.1"))
    assert proxied.audience is Audience.END_USER
    assert proxied.auth_source == "anonymous"

    # Remote host without secrets must fail closed
    remote = resolve_principal(_req(headers={"x-user-role": "admin"}, host="192.168.1.10"))
    assert remote.audience is Audience.END_USER
    assert remote.auth_source == "anonymous"


def test_policy_auth_settings_honored(monkeypatch):
    secret = "unit-test-secret-key-32bytes-min!!"
    monkeypatch.delenv("ARGUS_JWT_SECRET", raising=False)
    monkeypatch.delenv("ARGUS_ADMIN_TOKEN", raising=False)

    # Disabling allow_loopback_dev in GovernancePolicy.auth blocks loopback dev fallback
    monkeypatch.setattr(
        "app.api.egress.audience.get_governance_policy",
        lambda: SimpleNamespace(auth=AuthPolicy(jwt_algorithm="HS512", allow_loopback_dev=False)),
    )
    denied = resolve_principal(_req(host="127.0.0.1"))
    assert denied.audience is Audience.END_USER
    assert denied.auth_source == "anonymous"

    # Custom jwt_algorithm is honored
    monkeypatch.setenv("ARGUS_JWT_SECRET", secret)
    hs512_token = jwt.encode({"sub": "u512", "role": "admin"}, secret, algorithm="HS512")
    p = resolve_principal(_req(headers={"authorization": f"Bearer {hs512_token}"}))
    assert p.user_id == "u512"
    assert p.audience is Audience.ADMIN
    assert p.auth_source == "jwt"

    hs256_token = jwt.encode({"sub": "u256", "role": "admin"}, secret, algorithm="HS256")
    rejected = resolve_principal(_req(headers={"authorization": f"Bearer {hs256_token}"}))
    assert rejected.audience is Audience.END_USER
    assert rejected.auth_source == "anonymous"
