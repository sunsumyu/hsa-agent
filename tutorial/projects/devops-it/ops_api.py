"""独立研发与 IT 运维 Agent HTTP API（FastAPI + Argus 通用 EgressGate 流式出口）。

接口清单：
  GET  /ops/health           健康检查（含规则引擎 SHA-256 config_hash）
  GET  /ops/workbench        内置独立 HTML 工作台（SSE 对话 + 值班审批 + 执行记录 + 审计验链）
  POST /ops/chat             多轮运维对话与命令门禁（同步 JSON，经 filter_answer_text 过滤）
  POST /ops/chat/stream      多轮运维 SSE 流式对话（经 Argus EgressGate 按受众分级放行）
  POST /ops/approvals/issue  签发生产变更一次性值班审批令牌（仅管理员令牌可调用）
  GET  /ops/executions       查询命令执行记录（仅管理员令牌可调用）
  GET  /ops/audit/verify     校验 SHA-256 哈希链审计日志（仅管理员令牌可调用）
  GET  /ops/rules            查看已加载 YAML 规则集与 config_hash（仅管理员令牌可调用）
"""

from __future__ import annotations

import hmac
import importlib.util
import os
import sys
from pathlib import Path
from typing import Iterator, Optional

from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException
from fastapi.responses import HTMLResponse, StreamingResponse
from pydantic import BaseModel, Field

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def _load(alias: str, filename: str):
    if alias in sys.modules:
        return sys.modules[alias]
    spec = importlib.util.spec_from_file_location(alias, HERE / filename)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[alias] = mod
    spec.loader.exec_module(mod)
    return mod


from app.api.egress import (  # noqa: E402
    Audience,
    ContentClass,
    EgressGate,
    OutboundItem,
    Transport,
    filter_answer_text,
)
from app.api.events.sse_contract import SSEEventType  # noqa: E402

ops_agent_mod = _load("ops_agent_mod", "ops_agent.py")
WORKBENCH_HTML_PATH = HERE / "workbench.html"


class OpsChatRequest(BaseModel):
    session_id: str = Field(..., min_length=1)
    user_id: str = Field(..., min_length=1)
    message: str = ""
    env: str = ""
    command: str = ""
    raw_output: str = ""
    confirm_token: str = ""


class OpsApprovalRequest(BaseModel):
    env: str = Field(..., min_length=1)
    command: str = Field(..., min_length=1)


def _is_valid_admin_token(x_admin_token: Optional[str]) -> bool:
    expected = (os.getenv("OPS_ADMIN_TOKEN") or "").strip()
    if not expected or not x_admin_token:
        return False
    return hmac.compare_digest(x_admin_token.strip(), expected)


def _resolve_ops_audience(x_admin_token: Optional[str]) -> Audience:
    return Audience.ADMIN if _is_valid_admin_token(x_admin_token) else Audience.END_USER


def _require_admin(x_admin_token: Optional[str] = Header(default=None, alias="X-Admin-Token")) -> None:
    expected = (os.getenv("OPS_ADMIN_TOKEN") or "").strip()
    if not expected:
        raise HTTPException(status_code=503, detail="未配置 OPS_ADMIN_TOKEN，管理员接口已关闭")
    if not x_admin_token or not hmac.compare_digest(x_admin_token.strip(), expected):
        raise HTTPException(status_code=403, detail="管理员令牌无效")


def _public_progress_message(node: str) -> str:
    """面向普通用户的自然中文进度文案，不暴露内部节点名或工具函数名。"""
    return {
        "ALIGNER": "正在核实会话信息…",
        "PLANNER": "正在分析运维请求…",
        "EXECUTOR": "正在为您查询监控与手册…",
        "HUMAN_APPROVAL": "正在提交人工审批…",
        "REPORTER": "正在整理回复…",
    }.get(str(node or "").upper(), "正在为您处理…")


def iter_ops_sse_frames(res, *, audience: Audience) -> Iterator[str]:
    gate = EgressGate(audience=audience, transport=Transport.TYPED_SSE, domain="devops-it")
    for ev in res.trace_events:
        kind = ev.get("kind")
        if kind == "progress":
            node = str(ev.get("node", ""))
            if audience == Audience.ADMIN:
                item = OutboundItem.progress({"node": node, "message": str(ev.get("message", ""))})
            else:
                item = OutboundItem.progress({"message": _public_progress_message(node)})
        elif kind == "reasoning":
            item = OutboundItem.thought(ContentClass.REASONING, str(ev.get("node", "")), str(ev.get("text", "")))
        elif kind == "tool_io":
            item = OutboundItem(ContentClass.TOOL_IO, SSEEventType.ACTION, ev.get("payload") or {})
        elif kind == "answer":
            item = OutboundItem.answer(str(ev.get("text", "")))
        else:
            continue
        yield from gate.render(item)
    yield from gate.render(OutboundItem.control())
    yield from gate.close()


def build_router(agent) -> APIRouter:
    router = APIRouter(prefix="/ops", tags=["devops-it"])

    @router.get("/health")
    def health():
        return {
            "ok": True,
            "llm_enabled": agent.llm is not None,
            "rule_config_hash": agent.rule_engine.config_hash,
            "runbook_count": len(agent.runbook_rag.docs),
        }

    @router.get("/workbench", response_class=HTMLResponse)
    def workbench():
        if not WORKBENCH_HTML_PATH.exists():
            raise HTTPException(status_code=404, detail="workbench.html 未找到")
        return HTMLResponse(WORKBENCH_HTML_PATH.read_text(encoding="utf-8"))

    @router.post("/chat")
    def chat(req: OpsChatRequest):
        res = agent.handle_message(
            session_id=req.session_id,
            user_id=req.user_id,
            message=req.message,
            env=req.env,
            command=req.command,
            raw_output=req.raw_output,
            confirm_token=req.confirm_token,
        )
        payload = res.to_dict()
        payload["public_reply"] = filter_answer_text(payload["public_reply"], domain="devops-it")
        return payload

    @router.post("/chat/stream")
    def chat_stream(
        req: OpsChatRequest,
        x_admin_token: Optional[str] = Header(default=None, alias="X-Admin-Token"),
    ):
        audience = _resolve_ops_audience(x_admin_token)
        res = agent.handle_message(
            session_id=req.session_id,
            user_id=req.user_id,
            message=req.message,
            env=req.env,
            command=req.command,
            raw_output=req.raw_output,
            confirm_token=req.confirm_token,
        )
        return StreamingResponse(
            iter_ops_sse_frames(res, audience=audience),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @router.post("/approvals/issue", dependencies=[Depends(_require_admin)])
    def issue_approval(req: OpsApprovalRequest):
        tok = agent.store.issue_token(req.env, req.command)
        return {"env": req.env, "command": req.command, "confirm_token": tok}

    @router.get("/executions", dependencies=[Depends(_require_admin)])
    def list_executions():
        return {"executions": agent.store.list_executions()}

    @router.get("/audit/verify", dependencies=[Depends(_require_admin)])
    def verify_audit():
        valid, count = agent.store.verify_audit()
        return {"valid": valid, "entry_count": count}

    @router.get("/rules", dependencies=[Depends(_require_admin)])
    def list_rules():
        return {
            "config_hash": agent.rule_engine.config_hash,
            "rules": [r.model_dump() for r in agent.rule_engine.list_rules(enabled_only=False)],
        }

    @router.get("/pg/health", dependencies=[Depends(_require_admin)])
    def pg_health():
        pg_uri = (os.getenv("OPS_PG_URI") or os.getenv("POSTGRES_URI") or "").strip()
        if not pg_uri:
            raise HTTPException(status_code=503, detail="未配置 OPS_PG_URI 或 POSTGRES_URI")
        adapter = _load("ops_pg_health_mod", "pg_health_adapter.py")
        res = adapter.inspect_pg_health_readonly(pg_uri)
        h = agent.store.record_audit("admin", "pg_health_inspect", res["status"], f"db={res['database']};tables={res['table_count']}")
        res["audit_hash"] = h
        return res

    @router.get("/mysql/health", dependencies=[Depends(_require_admin)])
    def mysql_health():
        pw = (os.getenv("OPS_MYSQL_PASSWORD") or "").strip()
        if not pw:
            raise HTTPException(status_code=503, detail="未配置 OPS_MYSQL_PASSWORD")
        mod = _load("ops_mysql_health_mod", "mysql_health_adapter.py")
        res = mod.inspect_mysql_health_readonly(
            host=(os.getenv("OPS_MYSQL_HOST") or "127.0.0.1").strip() or "127.0.0.1",
            port=int((os.getenv("OPS_MYSQL_PORT") or "3307").strip() or "3307"),
            user=(os.getenv("OPS_MYSQL_USER") or "root").strip() or "root",
            password=pw,
        )
        h = agent.store.record_audit("admin", "mysql_health_inspect", res["status"], f"dbs={res['database_count']};threads={res['threads_connected']}")
        res["audit_hash"] = h
        return res

    @router.get("/keep/alerts", dependencies=[Depends(_require_admin)])
    def list_keep_alerts(limit: int = 20):
        base_url = (os.getenv("KEEP_API_URL") or "").strip()
        api_key = (os.getenv("KEEP_API_KEY") or "").strip()
        if not base_url or not api_key:
            raise HTTPException(status_code=503, detail="未配置 KEEP_API_URL / KEEP_API_KEY")
        adapter = _load("keep_ops_adapter_mod", "keep_ops_adapter.py").KeepAIOpsAdapter(base_url, api_key)
        return {"source": "keephq/keep", "alerts": adapter.list_alerts(limit=limit)}

    @router.get("/prometheus/targets", dependencies=[Depends(_require_admin)])
    def prometheus_targets():
        prom_url = (os.getenv("PROMETHEUS_URL") or "http://127.0.0.1:9090").strip()
        adapter = _load("prom_ops_adapter_mod", "prometheus_ops_adapter.py").PrometheusOpsAdapter(prom_url)
        res = adapter.list_targets()
        h = agent.store.record_audit("admin", "prometheus_targets", res["status"], f"total={res['total']};down={res['down_count']}")
        res["audit_hash"] = h
        return res

    @router.get("/prometheus/alerts", dependencies=[Depends(_require_admin)])
    def prometheus_alerts():
        prom_url = (os.getenv("PROMETHEUS_URL") or "http://127.0.0.1:9090").strip()
        adapter = _load("prom_ops_adapter_mod", "prometheus_ops_adapter.py").PrometheusOpsAdapter(prom_url)
        res = adapter.list_alerts()
        h = agent.store.record_audit("admin", "prometheus_alerts", res["status"], f"count={res['count']}")
        res["audit_hash"] = h
        return res

    @router.get("/grafana/health", dependencies=[Depends(_require_admin)])
    def grafana_health():
        import json
        import urllib.request

        graf_url = (os.getenv("GRAFANA_URL") or "http://127.0.0.1:3000").strip().rstrip("/")
        with urllib.request.urlopen(f"{graf_url}/api/health", timeout=5.0) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        db_ok = data.get("database") == "ok"
        h = agent.store.record_audit("admin", "grafana_health", "done" if db_ok else "pending_human", f"db={data.get('database')};ver={data.get('version')}")
        return {"status": "done" if db_ok else "pending_human", "grafana_url": graf_url, "health": data, "audit_hash": h}

    return router


def create_app(db_path: Path | str | None = None, *, seed_demo: bool = False) -> FastAPI:
    eff_db = Path(db_path) if db_path else HERE / "data" / "devops_it.db"
    eff_db.parent.mkdir(parents=True, exist_ok=True)
    agent = ops_agent_mod.DevOpsAgent(eff_db)
    if seed_demo:
        agent.store.seed_demo_data()

    app = FastAPI(title="DevOps IT Agent (Argus Core Powered, Standalone)")
    app.state.agent = agent
    app.include_router(build_router(agent))
    return app


app = create_app(seed_demo=True)

if __name__ == "__main__":
    import asyncio
    import uvicorn

    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    port = int(os.getenv("OPS_PORT", "8012"))
    cfg = uvicorn.Config(app, host="127.0.0.1", port=port, loop="none")
    asyncio.run(uvicorn.Server(cfg).serve())
