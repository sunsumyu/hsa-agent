"""独立人力资源（HR）Agent HTTP API（FastAPI + Argus 通用 EgressGate 流式出口）。"""

from __future__ import annotations

import hmac
import importlib.util
import os
import sys
from pathlib import Path
from typing import Iterator, List, Optional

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

hr_agent_mod = _load("hr_agent_mod", "hr_agent.py")
WORKBENCH_HTML_PATH = HERE / "workbench.html"


class HRChatRequest(BaseModel):
    session_id: str = Field(..., min_length=1)
    user_id: str = Field(..., min_length=1)
    message: str = Field(..., min_length=1)
    policy_version: str = ""
    candidate_name: str = ""
    candidate_skills: Optional[List[str]] = None
    required_skills: Optional[List[str]] = None
    note: str = ""


def _is_valid_admin_token(x_admin_token: Optional[str]) -> bool:
    expected = (os.getenv("HR_ADMIN_TOKEN") or "").strip()
    if not expected or not x_admin_token:
        return False
    return hmac.compare_digest(x_admin_token.strip(), expected)


def _resolve_hr_audience(x_admin_token: Optional[str]) -> Audience:
    return Audience.ADMIN if _is_valid_admin_token(x_admin_token) else Audience.END_USER


def _require_admin(x_admin_token: Optional[str] = Header(default=None, alias="X-Admin-Token")) -> None:
    expected = (os.getenv("HR_ADMIN_TOKEN") or "").strip()
    if not expected:
        raise HTTPException(status_code=503, detail="未配置 HR_ADMIN_TOKEN，管理员接口已关闭")
    if not x_admin_token or not hmac.compare_digest(x_admin_token.strip(), expected):
        raise HTTPException(status_code=403, detail="管理员令牌无效")


def _public_progress_message(node: str) -> str:
    """面向普通员工的自然中文进度文案，不暴露内部节点名或工具函数名。"""
    return {
        "ALIGNER": "正在核实会话信息…",
        "PLANNER": "正在理解您的问题…",
        "EXECUTOR": "正在查阅员工手册与制度…",
        "HUMAN_APPROVAL": "正在提交人工审批…",
        "REPORTER": "正在整理回复…",
    }.get(str(node or "").upper(), "正在为您处理…")


def iter_hr_sse_frames(res, *, audience: Audience) -> Iterator[str]:
    gate = EgressGate(audience=audience, transport=Transport.TYPED_SSE, domain="hr")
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
    router = APIRouter(prefix="/hr", tags=["hr"])

    @router.get("/health")
    def health():
        return {
            "ok": True,
            "llm_enabled": agent.llm is not None,
            "rule_config_hash": agent.rule_engine.config_hash,
            "policy_count": len(agent.handbook_rag.docs),
        }

    @router.get("/workbench", response_class=HTMLResponse)
    def workbench():
        if not WORKBENCH_HTML_PATH.exists():
            raise HTTPException(status_code=404, detail="workbench.html 未找到")
        return HTMLResponse(WORKBENCH_HTML_PATH.read_text(encoding="utf-8"))

    @router.post("/chat")
    def chat(req: HRChatRequest):
        res = agent.handle_message(
            session_id=req.session_id,
            user_id=req.user_id,
            message=req.message,
            policy_version=req.policy_version,
            candidate_name=req.candidate_name,
            candidate_skills=set(req.candidate_skills or []),
            required_skills=set(req.required_skills or []),
            note=req.note,
        )
        payload = res.to_dict()
        payload["public_reply"] = filter_answer_text(payload["public_reply"], domain="hr")
        return payload

    @router.post("/chat/stream")
    def chat_stream(
        req: HRChatRequest,
        x_admin_token: Optional[str] = Header(default=None, alias="X-Admin-Token"),
    ):
        audience = _resolve_hr_audience(x_admin_token)
        res = agent.handle_message(
            session_id=req.session_id,
            user_id=req.user_id,
            message=req.message,
            policy_version=req.policy_version,
            candidate_name=req.candidate_name,
            candidate_skills=set(req.candidate_skills or []),
            required_skills=set(req.required_skills or []),
            note=req.note,
        )
        return StreamingResponse(
            iter_hr_sse_frames(res, audience=audience),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @router.get("/audit/verify", dependencies=[Depends(_require_admin)])
    def verify_audit():
        valid, count = hr_agent_mod.verify_hr_audit(agent.db_path)
        return {"valid": valid, "entry_count": count}

    @router.get("/rules", dependencies=[Depends(_require_admin)])
    def list_rules():
        return {
            "config_hash": agent.rule_engine.config_hash,
            "rules": [r.model_dump() for r in agent.rule_engine.list_rules(enabled_only=False)],
        }

    @router.get("/jzo2o/staff", dependencies=[Depends(_require_admin)])
    def list_jzo2o_staff():
        pg_uri = (os.getenv("HR_JZO2O_PG_URI") or os.getenv("POSTGRES_URI") or "").strip()
        if not pg_uri:
            raise HTTPException(status_code=503, detail="未配置 HR_JZO2O_PG_URI 或 POSTGRES_URI")
        schema = (os.getenv("HR_JZO2O_PG_SCHEMA") or "jzo2o_demo").strip() or "jzo2o_demo"
        adapter = _load("hr_jzo2o_staff_mod", "jzo2o_staff_pg.py").Jzo2oStaffPostgresAdapter(pg_uri, schema=schema)
        staff = adapter.list_staff()
        h = agent.graph._record_audit("admin", "jzo2o_staff_list", "done", f"schema={schema};count={len(staff)}")
        return {"schema": schema, "staff": staff, "audit_hash": h}

    @router.get("/jzo2o/mysql-staff", dependencies=[Depends(_require_admin)])
    def list_jzo2o_mysql_staff():
        pw = (os.getenv("HR_JZO2O_MYSQL_PASSWORD") or "").strip()
        if not pw:
            raise HTTPException(status_code=503, detail="未配置 HR_JZO2O_MYSQL_PASSWORD")
        mod = _load("hr_jzo2o_staff_mysql_mod", "jzo2o_staff_mysql.py")
        staff = mod.list_jzo2o_mysql_staff(
            host=(os.getenv("HR_JZO2O_MYSQL_HOST") or "127.0.0.1").strip() or "127.0.0.1",
            port=int((os.getenv("HR_JZO2O_MYSQL_PORT") or "3307").strip() or "3307"),
            user=(os.getenv("HR_JZO2O_MYSQL_USER") or "root").strip() or "root",
            password=pw,
            database=(os.getenv("HR_JZO2O_MYSQL_DB") or "jzo2o-customer").strip() or "jzo2o-customer",
        )
        h = agent.graph._record_audit("admin", "jzo2o_mysql_staff_list", "done", f"count={len(staff)}")
        return {"source": "jzo2o-customer(mysql)", "staff": staff, "audit_hash": h}

    @router.get("/horilla/employees", dependencies=[Depends(_require_admin)])
    def list_horilla_employees(page_size: int = 20):
        base_url = (os.getenv("HORILLA_API_URL") or "").strip()
        token = (os.getenv("HORILLA_API_TOKEN") or "").strip()
        if not base_url or not token:
            raise HTTPException(status_code=503, detail="未配置 HORILLA_API_URL / HORILLA_API_TOKEN")
        adapter = _load("horilla_hr_adapter_mod", "horilla_hr_adapter.py").HorillaHRAdapter(base_url, token)
        return {"source": "horilla/horilla-hr", "employees": adapter.list_employees(page_size=page_size)}

    return router


def create_app(db_path: Path | str | None = None) -> FastAPI:
    eff_db = Path(db_path) if db_path else HERE / "data" / "hr_agent.db"
    eff_db.parent.mkdir(parents=True, exist_ok=True)
    agent = hr_agent_mod.HRAgent(eff_db)

    app = FastAPI(title="HR Agent (Argus Core Powered, Standalone)")
    app.state.agent = agent
    app.include_router(build_router(agent))
    return app


app = create_app()

if __name__ == "__main__":
    import asyncio
    import uvicorn

    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    port = int(os.getenv("HR_PORT", "8014"))
    cfg = uvicorn.Config(app, host="127.0.0.1", port=port, loop="none")
    asyncio.run(uvicorn.Server(cfg).serve())
