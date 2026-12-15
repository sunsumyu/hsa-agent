"""[出口门禁守卫] 路由分面：每条已注册路由必须显式归类；运维面对非管理员一律 403 且不触达处理函数。"""

import ast
import importlib
import pathlib

import pytest
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.testclient import TestClient

from app.api.egress import register_plane_guard
from app.api.egress.policy import (
    OPS_PLANE,
    ROUTE_PLANE,
    USER_PLANE,
    classify_request,
    is_api_request,
    normalize_api_path,
)

# 与 app/main.py 实际挂载的基础路由模块一一对应（域路由由 DomainRegistry 动态挂载并一并核对）
ROUTER_MODULES = (
    "app.api.routes.palace",
    "app.api.routes.misc",
    "app.api.routes.graph_state",
    "app.api.routes.chat",
    "app.api.routes.memory",
    "app.api.routes.usage",
    "app.api.routes.prompts",
    "app.api.routes.sessions",
    "app.api.routes.streams",
    "app.api.routes.evaluation",
    "app.api.routes.capabilities",
    "app.api.routes.governance",
)
MAIN_PY = pathlib.Path(__file__).resolve().parents[3] / "app" / "main.py"


def _registered_routes():
    from cores.domains.registry import DomainRegistry

    routes = []
    routers = [importlib.import_module(m).router for m in ROUTER_MODULES]
    for plugin in DomainRegistry.get_plugins():
        routers.extend(plugin.get_routers())
    for router in routers:
        for route in router.routes:
            for method in sorted(getattr(route, "methods", None) or []):
                if method not in ("HEAD", "OPTIONS"):
                    routes.append((method, normalize_api_path(route.path)))
    return sorted(set(routes))


def _routers_mounted_in_main():
    tree = ast.parse(MAIN_PY.read_text(encoding="utf-8"))
    alias_to_module = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module and node.module.startswith("app."):
            for alias in node.names:
                if alias.name == "router":
                    alias_to_module[alias.asname or alias.name] = node.module
    mounted = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "include_router":
            for arg in node.args:
                if isinstance(arg, ast.Name) and arg.id in alias_to_module:
                    mounted.add(alias_to_module[arg.id])
    return mounted


def test_router_module_list_matches_main_py():
    assert set(ROUTER_MODULES) == _routers_mounted_in_main(), "main.py 新挂载的路由模块必须同步登记到分面守卫测试"


def test_every_registered_api_route_is_explicitly_classified():
    rules = {(method, path) for method, path, _plane in ROUTE_PLANE}
    assert len(rules) == len(ROUTE_PLANE), "分面登记表存在重复的 (方法, 路径)"
    registered = set(_registered_routes())
    seen_rules = set()
    for method, path in _registered_routes():
        if path == "/legal" or path.startswith("/legal/"):
            assert classify_request(method, path) == USER_PLANE, "法律域路由自带令牌与伦理墙校验，应透传"
            continue
        assert (method, path) in rules, f"路由未在分面登记表中显式归类: {method} {path}"
        seen_rules.add((method, path))
        plane = next(plane for rule_method, rule_path, plane in ROUTE_PLANE if (rule_method, rule_path) == (method, path))
        assert classify_request(method, path) == plane
    assert seen_rules == rules, "分面登记表里存在没有对应路由的失效条目"


def test_ops_plane_covers_every_management_route():
    ops = {path for method, path, plane in ROUTE_PLANE if plane == OPS_PLANE}
    for management in ("/api/prompts/save", "/api/prompts/rollback", "/api/prompts/{prompt_id}/details",
                       "/api/eval/runs", "/api/usage/stats", "/api/memory/summary", "/agent/fork", "/agent/models/probe"):
        assert management in ops
    user = {path for method, path, plane in ROUTE_PLANE if plane == USER_PLANE}
    for business in ("/agent/chat", "/agent/history", "/agent/sessions/{session_id}", "/agent/update_state",
                     "/agent/citations/{citation_id}", "/api/v1/streams/{stream_id}/resume"):
        assert business in user
    assert "/agent/sessions/backfill" not in user


@pytest.mark.parametrize(
    "method,path,expected",
    [
        ("GET", "/agent/history", USER_PLANE),
        ("GET", "/agent/history/", USER_PLANE),               # 末尾斜杠
        ("GET", "/agent/models", USER_PLANE),
        ("POST", "/agent/models/probe", OPS_PLANE),
        ("POST", "/agent/chat", USER_PLANE),
        ("GET", "/agent/sessions/abc/topics", USER_PLANE),
        ("POST", "/agent/sessions/backfill", OPS_PLANE),
        ("GET", "/api/v1/streams/abc/resume", USER_PLANE),
        ("GET", "/api/prompts/list", OPS_PLANE),
        ("GET", "/api/prompts/list/", OPS_PLANE),
        ("GET", "/palace/graph", OPS_PLANE),
        ("GET", "/docs", OPS_PLANE),
        ("GET", "/openapi.json", OPS_PLANE),
        ("GET", "/agent/brand-new-unregistered", OPS_PLANE),  # 未登记的 API 路由默认锁死
        ("GET", "/agent/../api/prompts/list", OPS_PLANE),     # 含相对段的路径按最严处理
        ("GET", "/legal/chat", USER_PLANE),
        ("GET", "/legal", USER_PLANE),
        ("GET", "/legal/workbench", USER_PLANE),
        ("GET", "/", None),                                   # 静态资源 / 单页应用不归分面守卫管辖
        ("GET", "/assets/app.js", None),
        ("GET", "/palace", None),                             # 单页应用前端路由（无尾斜杠）不是 API
    ],
)
def test_request_classification(method, path, expected):
    assert classify_request(method, path) == expected
    assert is_api_request(normalize_api_path(path)) == (expected is not None)


def _guarded_app(calls):
    app = FastAPI()
    register_plane_guard(app)  # 与 main.py 相同的注册顺序：分面守卫在内，CORS 在外
    app.add_middleware(CORSMiddleware, allow_origins=["http://localhost:8080"], allow_methods=["*"], allow_headers=["*"])

    @app.get("/api/probe/secret")
    async def secret():
        calls.append("secret")
        return {"ok": True}

    @app.post("/agent/chat")
    async def chat():
        calls.append("chat")
        return {"ok": True}

    @app.get("/legal/probe")
    async def legal():
        calls.append("legal")
        return {"ok": True}

    @app.get("/")
    async def spa():
        calls.append("spa")
        return {"ok": True}

    return app


@pytest.fixture
def no_admin_token(monkeypatch):
    monkeypatch.delenv("ARGUS_ADMIN_TOKEN", raising=False)


@pytest.fixture
def admin_token(monkeypatch):
    monkeypatch.setenv("ARGUS_ADMIN_TOKEN", "s3cret-token")


def test_ops_route_is_forbidden_for_non_admin_without_reaching_handler(no_admin_token):
    calls = []
    client = TestClient(_guarded_app(calls), headers={"Origin": "http://localhost:8080"})
    resp = client.get("/api/probe/secret", headers={"X-User-Role": "admin"})
    assert resp.status_code == 403
    assert resp.json() == {"ok": False, "error": "无权访问该资源"}
    assert resp.headers.get("access-control-allow-origin") == "http://localhost:8080", "403 响应应携带跨域头"
    assert calls == []


def test_ops_route_reaches_handler_only_with_valid_token(no_admin_token, admin_token):
    calls = []
    client = TestClient(_guarded_app(calls))
    assert client.get("/api/probe/secret").status_code == 403
    assert client.get("/api/probe/secret", headers={"Authorization": "Bearer wrong"}).status_code == 403
    assert calls == []
    assert client.get("/api/probe/secret", headers={"Authorization": "Bearer s3cret-token"}).status_code == 200
    assert calls == ["secret"]


def test_user_plane_spa_and_legal_routes_are_not_blocked(no_admin_token):
    calls = []
    client = TestClient(_guarded_app(calls))
    assert client.post("/agent/chat").status_code == 200
    assert client.get("/legal/probe").status_code == 200
    assert client.get("/").status_code == 200
    assert calls == ["chat", "legal", "spa"]


def test_unregistered_api_route_is_locked_by_default(no_admin_token):
    client = TestClient(_guarded_app([]))
    assert client.get("/agent/brand-new-unregistered").status_code == 403  # 而不是 404
