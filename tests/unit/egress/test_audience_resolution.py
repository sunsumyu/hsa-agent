"""[出口门禁守卫] 受众确认：特权只来自服务端可验证的事实，不来自客户端自报的请求头。"""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi import Request

from app.api.egress.audience import resolve_audience
from app.api.egress.contracts import Audience

REMOTE = "203.0.113.9"


def _request(host=REMOTE, headers=None):
    return SimpleNamespace(headers=dict(headers or {}), client=SimpleNamespace(host=host))


@pytest.fixture
def no_admin_token(monkeypatch):
    monkeypatch.delenv("ARGUS_ADMIN_TOKEN", raising=False)


@pytest.fixture
def admin_token(monkeypatch):
    monkeypatch.setenv("ARGUS_ADMIN_TOKEN", "s3cret-token")


def test_remote_request_without_proof_is_end_user(no_admin_token):
    assert resolve_audience(_request()) is Audience.END_USER


def test_spoofed_role_header_never_grants_admin(no_admin_token, admin_token):
    """X-User-Role 是客户端可自报的请求头，任何取值都不得获得管理员视图。"""
    for headers in ({"X-User-Role": "admin"}, {"X-User-Role": "super_admin"}, {"X-User-Role": "auditor_admin"}):
        assert resolve_audience(_request(headers=headers)) is Audience.END_USER


def test_direct_loopback_is_admin_only_while_no_token_configured(no_admin_token):
    for host in ("127.0.0.1", "::1", "localhost"):
        assert resolve_audience(_request(host=host)) is Audience.ADMIN


def test_loopback_without_token_stops_being_admin_once_token_is_configured(admin_token):
    """配置令牌即进入严格模式：本机直连不再自动获得管理员视图。"""
    assert resolve_audience(_request(host="127.0.0.1")) is Audience.END_USER


@pytest.mark.parametrize("forwarding_header", ["X-Forwarded-For", "X-Real-IP", "X-Forwarded-Host", "X-Forwarded-Proto"])
def test_proxied_request_is_not_treated_as_direct_loopback(no_admin_token, forwarding_header):
    assert resolve_audience(_request(host="127.0.0.1", headers={forwarding_header: "10.0.0.1"})) is Audience.END_USER


def test_matching_token_grants_admin(admin_token):
    for headers in ({"Authorization": "Bearer s3cret-token"}, {"X-Argus-Admin-Token": "s3cret-token"}):
        assert resolve_audience(_request(headers=headers)) is Audience.ADMIN


def test_wrong_or_missing_token_is_end_user_even_on_loopback(admin_token):
    for headers in ({}, {"Authorization": "Bearer nope"}, {"Authorization": "Bearer"}, {"X-Argus-Admin-Token": "s3cret-toke"}):
        assert resolve_audience(_request(host="127.0.0.1", headers=headers)) is Audience.END_USER


def test_header_lookup_is_case_insensitive_and_ignores_non_strings(admin_token):
    assert resolve_audience(_request(headers={"AUTHORIZATION": "Bearer s3cret-token"})) is Audience.ADMIN
    # MagicMock(spec=Request) 形态的请求：属性存在但不是字符串，一律视为缺失
    mocked = MagicMock(spec=Request)
    mocked.headers = MagicMock()
    mocked.client = MagicMock()
    assert resolve_audience(mocked) is Audience.END_USER
