"""独立采购与供应链 Agent HTTP API（FastAPI + Argus 通用 EgressGate 流式出口）。"""

from __future__ import annotations

import hmac
import importlib.util
import os
import sys
from pathlib import Path
from typing import Dict, Iterator, Optional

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

proc_agent_mod = _load("proc_agent_mod", "proc_agent.py")
proc_rules = _load("proc_service_mvp", "procurement_service.py")
WORKBENCH_HTML_PATH = HERE / "workbench.html"


class ProcPORequest(BaseModel):
    session_id: str = Field(..., min_length=1)
    user_id: str = Field(..., min_length=1)
    vendor_id: str = Field(..., min_length=1)
    vendor_name: str = Field(..., min_length=1)
    qty: int
    unit_price_cents: int
    tax_rate: float = 0.0
    freight_cents: int = 0
    competitor_quotes: Optional[Dict[str, int]] = None
    confirm_token: str = ""


class ProcPolicyChatRequest(BaseModel):
    session_id: str = Field(..., min_length=1)
    user_id: str = Field(..., min_length=1)
    message: str = Field(..., min_length=1)


class ProcApprovalRequest(BaseModel):
    vendor_id: str = Field(..., min_length=1)
    qty: int = Field(..., gt=0)
    unit_price_cents: int = Field(..., gt=0)


class Jzo2oPORequest(BaseModel):
    session_id: str = Field(..., min_length=1)
    user_id: str = Field(..., min_length=1)
    vendor: str = Field(..., min_length=1, description="JZO2O serve_provider 的 code 或名称（如 机构00）")
    qty: int
    unit_price_cents: int
    tax_rate: float = 0.0
    freight_cents: int = 0
    competitor_quotes: Optional[Dict[str, int]] = None
    confirm_token: str = ""


def _is_valid_admin_token(x_admin_token: Optional[str]) -> bool:
    expected = (os.getenv("PROC_ADMIN_TOKEN") or "").strip()
    if not expected or not x_admin_token:
        return False
    return hmac.compare_digest(x_admin_token.strip(), expected)


def _resolve_proc_audience(x_admin_token: Optional[str]) -> Audience:
    return Audience.ADMIN if _is_valid_admin_token(x_admin_token) else Audience.END_USER


def _require_admin(x_admin_token: Optional[str] = Header(default=None, alias="X-Admin-Token")) -> None:
    expected = (os.getenv("PROC_ADMIN_TOKEN") or "").strip()
    if not expected:
        raise HTTPException(status_code=503, detail="未配置 PROC_ADMIN_TOKEN，管理员接口已关闭")
    if not x_admin_token or not hmac.compare_digest(x_admin_token.strip(), expected):
        raise HTTPException(status_code=403, detail="管理员令牌无效")


def _public_progress_message(node: str) -> str:
    """面向普通用户的自然中文进度文案，不暴露内部节点名或工具函数名。"""
    return {
        "ALIGNER": "正在核实会话信息…",
        "PLANNER": "正在理解您的采购咨询…",
        "EXECUTOR": "正在核查采购制度与供应商信息…",
        "HUMAN_APPROVAL": "正在提交人工审批…",
        "REPORTER": "正在整理回复…",
    }.get(str(node or "").upper(), "正在为您处理…")


def iter_proc_sse_frames(res, *, audience: Audience) -> Iterator[str]:
    gate = EgressGate(audience=audience, transport=Transport.TYPED_SSE, domain="procurement")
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
    router = APIRouter(prefix="/proc", tags=["procurement"])

    @router.get("/health")
    def health():
        return {
            "ok": True,
            "llm_enabled": agent.llm is not None,
            "rule_config_hash": agent.rule_engine.config_hash,
            "policy_count": len(agent.policy_rag.docs),
        }

    @router.get("/workbench", response_class=HTMLResponse)
    def workbench():
        if not WORKBENCH_HTML_PATH.exists():
            raise HTTPException(status_code=404, detail="workbench.html 未找到")
        return HTMLResponse(WORKBENCH_HTML_PATH.read_text(encoding="utf-8"))

    @router.post("/orders")
    def submit_order(req: ProcPORequest):
        vendor = proc_rules.VendorProfile(req.vendor_id, req.vendor_name)
        res = agent.submit_purchase_order(
            session_id=req.session_id,
            user_id=req.user_id,
            vendor=vendor,
            qty=req.qty,
            unit_price_cents=req.unit_price_cents,
            tax_rate=req.tax_rate,
            freight_cents=req.freight_cents,
            competitor_quotes=req.competitor_quotes,
            confirm_token=req.confirm_token,
        )
        payload = res.to_dict()
        payload["public_reply"] = filter_answer_text(payload["public_reply"], domain="procurement")
        return payload

    @router.post("/chat/stream")
    def chat_stream(
        req: ProcPolicyChatRequest,
        x_admin_token: Optional[str] = Header(default=None, alias="X-Admin-Token"),
    ):
        audience = _resolve_proc_audience(x_admin_token)
        res = agent.ask_policy(session_id=req.session_id, user_id=req.user_id, message=req.message)
        return StreamingResponse(
            iter_proc_sse_frames(res, audience=audience),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @router.post("/approvals/issue", dependencies=[Depends(_require_admin)])
    def issue_approval(req: ProcApprovalRequest):
        tok = agent.issue_token(req.vendor_id, req.qty, req.unit_price_cents)
        return {"vendor_id": req.vendor_id, "confirm_token": tok}

    @router.get("/audit/verify", dependencies=[Depends(_require_admin)])
    def verify_audit():
        valid, count = proc_agent_mod.verify_proc_audit(agent.db_path)
        return {"valid": valid, "entry_count": count}

    @router.get("/rules", dependencies=[Depends(_require_admin)])
    def list_rules():
        return {
            "config_hash": agent.rule_engine.config_hash,
            "rules": [r.model_dump() for r in agent.rule_engine.list_rules(enabled_only=False)],
        }

    @router.get("/jzo2o/mysql-vendors")
    def list_jzo2o_mysql_vendors(limit: int = 20):
        pw = (os.getenv("PROC_JZO2O_MYSQL_PASSWORD") or "").strip()
        if not pw:
            raise HTTPException(status_code=503, detail="未配置 PROC_JZO2O_MYSQL_PASSWORD")
        mod = _load("proc_jzo2o_vendor_mysql_mod", "jzo2o_vendor_mysql.py")
        return mod.list_jzo2o_mysql_vendors(
            host=(os.getenv("PROC_JZO2O_MYSQL_HOST") or "127.0.0.1").strip() or "127.0.0.1",
            port=int((os.getenv("PROC_JZO2O_MYSQL_PORT") or "3307").strip() or "3307"),
            user=(os.getenv("PROC_JZO2O_MYSQL_USER") or "root").strip() or "root",
            password=pw,
            database=(os.getenv("PROC_JZO2O_MYSQL_DB") or "jzo2o-customer").strip() or "jzo2o-customer",
            limit=limit,
        )

    @router.get("/jzo2o/vendors")
    def list_jzo2o_vendors():
        pg_uri = (os.getenv("PROC_JZO2O_PG_URI") or os.getenv("POSTGRES_URI") or "").strip()
        if not pg_uri:
            raise HTTPException(status_code=503, detail="未配置 PROC_JZO2O_PG_URI 或 POSTGRES_URI")
        schema = (os.getenv("PROC_JZO2O_PG_SCHEMA") or "jzo2o_demo").strip() or "jzo2o_demo"
        adapter = _load("proc_jzo2o_vendor_mod", "jzo2o_vendor_pg.py").Jzo2oVendorPostgresAdapter(pg_uri, schema=schema)
        return {"schema": schema, "vendors": adapter.list_vendors()}

    @router.post("/jzo2o/orders")
    def submit_jzo2o_order(req: Jzo2oPORequest):
        pg_uri = (os.getenv("PROC_JZO2O_PG_URI") or os.getenv("POSTGRES_URI") or "").strip()
        if not pg_uri:
            raise HTTPException(status_code=503, detail="未配置 PROC_JZO2O_PG_URI 或 POSTGRES_URI")
        schema = (os.getenv("PROC_JZO2O_PG_SCHEMA") or "jzo2o_demo").strip() or "jzo2o_demo"
        adapter = _load("proc_jzo2o_vendor_mod", "jzo2o_vendor_pg.py").Jzo2oVendorPostgresAdapter(pg_uri, schema=schema)
        try:
            vrec = adapter.get_vendor(req.vendor)
        except LookupError as exc:
            return {"status": "blocked", "public_reply": f"已拦截：{exc}", "session_id": req.session_id}
        vendor = proc_rules.VendorProfile(
            vrec.code,
            vrec.name,
            approved=(vrec.status == 0),
            blacklisted=(vrec.status != 0),
        )
        res = agent.submit_purchase_order(
            session_id=req.session_id,
            user_id=req.user_id,
            vendor=vendor,
            qty=req.qty,
            unit_price_cents=req.unit_price_cents,
            tax_rate=req.tax_rate,
            freight_cents=req.freight_cents,
            competitor_quotes=req.competitor_quotes,
            confirm_token=req.confirm_token,
        )
        payload = res.to_dict()
        payload["public_reply"] = filter_answer_text(payload["public_reply"], domain="procurement")
        payload["vendor_name"] = vrec.name
        payload["vendor_status"] = vrec.status
        return payload

    @router.get("/inventree/purchase-orders", dependencies=[Depends(_require_admin)])
    def list_inventree_pos(limit: int = 20):
        base_url = (os.getenv("INVENTREE_API_URL") or "").strip()
        token = (os.getenv("INVENTREE_API_TOKEN") or "").strip()
        if not base_url or not token:
            raise HTTPException(status_code=503, detail="未配置 INVENTREE_API_URL / INVENTREE_API_TOKEN")
        adapter = _load("inventree_proc_adapter_mod", "inventree_proc_adapter.py").InvenTreeProcurementAdapter(base_url, token)
        return {"source": "inventree/InvenTree", "purchase_orders": adapter.list_purchase_orders(limit=limit)}

    return router


def create_app(db_path: Path | str | None = None) -> FastAPI:
    eff_db = Path(db_path) if db_path else HERE / "data" / "procurement.db"
    eff_db.parent.mkdir(parents=True, exist_ok=True)
    agent = proc_agent_mod.ProcurementAgent(eff_db)

    app = FastAPI(title="Procurement Agent (Argus Core Powered, Standalone)")
    app.state.agent = agent
    app.include_router(build_router(agent))
    return app


app = create_app()

if __name__ == "__main__":
    import asyncio
    import uvicorn

    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    port = int(os.getenv("PROC_PORT", "8015"))
    cfg = uvicorn.Config(app, host="127.0.0.1", port=port, loop="none")
    asyncio.run(uvicorn.Server(cfg).serve())
