"""独立电商与内容运营 Agent HTTP API（FastAPI + Argus 通用 EgressGate 流式出口）。"""

from __future__ import annotations

import hmac
import importlib.util
import os
import sys
from pathlib import Path
from typing import Iterator, Optional

from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException
from fastapi.responses import HTMLResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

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

ecom_agent_mod = _load("ecom_agent_mod", "ecom_agent.py")
WORKBENCH_HTML_PATH = HERE / "workbench.html"


class EcomPublishRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    session_id: str = Field(..., min_length=1)
    user_id: str = Field(..., min_length=1)
    sku: str = Field(..., min_length=1)
    copy_text: str = Field(..., min_length=1, alias="copy")
    pim_price_yuan: float = Field(..., gt=0)
    cost_yuan: float = Field(..., ge=0)
    batch_publish: bool = False
    confirm_token: str = ""


class EcomPolicyChatRequest(BaseModel):
    session_id: str = Field(..., min_length=1)
    user_id: str = Field(..., min_length=1)
    message: str = Field(..., min_length=1)


class EcomApprovalRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    sku: str = Field(..., min_length=1)
    copy_text: str = Field(..., min_length=1, alias="copy")


class Jzo2oPublishRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    session_id: str = Field(..., min_length=1)
    user_id: str = Field(..., min_length=1)
    sku: str = Field(..., min_length=1, description="JZO2O serve_item 的 code 或服务名称（如 空调维修）")
    copy_text: str = Field(..., min_length=1, alias="copy")
    batch_publish: bool = False
    confirm_token: str = ""


def _is_valid_admin_token(x_admin_token: Optional[str]) -> bool:
    expected = (os.getenv("ECOM_ADMIN_TOKEN") or "").strip()
    if not expected or not x_admin_token:
        return False
    return hmac.compare_digest(x_admin_token.strip(), expected)


def _resolve_ecom_audience(x_admin_token: Optional[str]) -> Audience:
    return Audience.ADMIN if _is_valid_admin_token(x_admin_token) else Audience.END_USER


def _require_admin(x_admin_token: Optional[str] = Header(default=None, alias="X-Admin-Token")) -> None:
    expected = (os.getenv("ECOM_ADMIN_TOKEN") or "").strip()
    if not expected:
        raise HTTPException(status_code=503, detail="未配置 ECOM_ADMIN_TOKEN，管理员接口已关闭")
    if not x_admin_token or not hmac.compare_digest(x_admin_token.strip(), expected):
        raise HTTPException(status_code=403, detail="管理员令牌无效")


def _public_progress_message(node: str) -> str:
    """面向普通用户的自然中文进度文案，不暴露内部节点名或工具函数名。"""
    return {
        "ALIGNER": "正在核实会话信息…",
        "PLANNER": "正在理解您的问题…",
        "EXECUTOR": "正在核查合规规范与商品信息…",
        "HUMAN_APPROVAL": "正在提交人工审批…",
        "REPORTER": "正在整理回复…",
    }.get(str(node or "").upper(), "正在为您处理…")


def iter_ecom_sse_frames(res, *, audience: Audience) -> Iterator[str]:
    gate = EgressGate(audience=audience, transport=Transport.TYPED_SSE, domain="ecommerce-content")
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
    router = APIRouter(prefix="/ecom", tags=["ecommerce-content"])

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

    @router.post("/publish")
    def publish(req: EcomPublishRequest):
        res = agent.publish_copy(
            session_id=req.session_id,
            user_id=req.user_id,
            sku=req.sku,
            copy=req.copy_text,
            pim_price_yuan=req.pim_price_yuan,
            cost_yuan=req.cost_yuan,
            batch_publish=req.batch_publish,
            confirm_token=req.confirm_token,
        )
        payload = res.to_dict()
        payload["public_reply"] = filter_answer_text(payload["public_reply"], domain="ecommerce-content")
        return payload

    @router.post("/chat/stream")
    def chat_stream(
        req: EcomPolicyChatRequest,
        x_admin_token: Optional[str] = Header(default=None, alias="X-Admin-Token"),
    ):
        audience = _resolve_ecom_audience(x_admin_token)
        res = agent.ask_policy(session_id=req.session_id, user_id=req.user_id, message=req.message)
        return StreamingResponse(
            iter_ecom_sse_frames(res, audience=audience),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @router.post("/approvals/issue", dependencies=[Depends(_require_admin)])
    def issue_approval(req: EcomApprovalRequest):
        tok = agent.issue_token(req.sku, req.copy_text)
        return {"sku": req.sku, "confirm_token": tok}

    @router.get("/audit/verify", dependencies=[Depends(_require_admin)])
    def verify_audit():
        valid, count = ecom_agent_mod.verify_ecom_audit(agent.db_path)
        return {"valid": valid, "entry_count": count}

    @router.get("/rules", dependencies=[Depends(_require_admin)])
    def list_rules():
        return {
            "config_hash": agent.rule_engine.config_hash,
            "rules": [r.model_dump() for r in agent.rule_engine.list_rules(enabled_only=False)],
        }

    @router.get("/jzo2o/catalog")
    def list_jzo2o_catalog():
        pg_uri = (os.getenv("ECOM_JZO2O_PG_URI") or os.getenv("POSTGRES_URI") or "").strip()
        if not pg_uri:
            raise HTTPException(status_code=503, detail="未配置 ECOM_JZO2O_PG_URI 或 POSTGRES_URI")
        schema = (os.getenv("ECOM_JZO2O_PG_SCHEMA") or "jzo2o_demo").strip() or "jzo2o_demo"
        pim = _load("ecom_jzo2o_pim_mod", "jzo2o_pim_pg.py").Jzo2oPimPostgresAdapter(pg_uri, schema=schema)
        return {"schema": schema, "items": pim.list_catalog()}

    @router.post("/jzo2o/publish")
    def publish_with_jzo2o_pim(req: Jzo2oPublishRequest):
        pg_uri = (os.getenv("ECOM_JZO2O_PG_URI") or os.getenv("POSTGRES_URI") or "").strip()
        if not pg_uri:
            raise HTTPException(status_code=503, detail="未配置 ECOM_JZO2O_PG_URI 或 POSTGRES_URI")
        schema = (os.getenv("ECOM_JZO2O_PG_SCHEMA") or "jzo2o_demo").strip() or "jzo2o_demo"
        pim = _load("ecom_jzo2o_pim_mod", "jzo2o_pim_pg.py").Jzo2oPimPostgresAdapter(pg_uri, schema=schema)
        try:
            sku_rec = pim.get_sku(req.sku)
        except LookupError as exc:
            return {"status": "blocked", "public_reply": f"已拦截：{exc}", "session_id": req.session_id}
        if sku_rec.active_status != 2:
            return {
                "status": "blocked",
                "public_reply": f"已拦截：JZO2O 服务项「{sku_rec.name}」当前状态为禁用/草稿（active_status={sku_rec.active_status}），禁止上架发布。",
                "session_id": req.session_id,
            }
        res = agent.publish_copy(
            session_id=req.session_id,
            user_id=req.user_id,
            sku=sku_rec.code,
            copy=req.copy_text,
            pim_price_yuan=sku_rec.reference_price_yuan,
            cost_yuan=0.0,
            batch_publish=req.batch_publish,
            confirm_token=req.confirm_token,
        )
        payload = res.to_dict()
        payload["public_reply"] = filter_answer_text(payload["public_reply"], domain="ecommerce-content")
        payload["pim_name"] = sku_rec.name
        payload["pim_price_yuan"] = sku_rec.reference_price_yuan
        return payload

    @router.get("/mall/catalog")
    def list_mall_catalog(limit: int = 20):
        pw = (os.getenv("ECOM_MALL_MYSQL_PASSWORD") or "").strip()
        if not pw:
            raise HTTPException(status_code=503, detail="未配置 ECOM_MALL_MYSQL_PASSWORD")
        pim = _load("ecom_mall_pim_mod", "mall_pim_mysql.py").MallPimMySQLAdapter(
            host=(os.getenv("ECOM_MALL_MYSQL_HOST") or "127.0.0.1").strip() or "127.0.0.1",
            port=int((os.getenv("ECOM_MALL_MYSQL_PORT") or "3307").strip() or "3307"),
            user=(os.getenv("ECOM_MALL_MYSQL_USER") or "root").strip() or "root",
            password=pw,
            database=(os.getenv("ECOM_MALL_MYSQL_DB") or "mall").strip() or "mall",
        )
        return {"source": "macrozheng/mall(mysql)", "items": pim.list_catalog(limit=limit)}

    @router.post("/mall/publish")
    def publish_with_mall_pim(req: Jzo2oPublishRequest):
        pw = (os.getenv("ECOM_MALL_MYSQL_PASSWORD") or "").strip()
        if not pw:
            raise HTTPException(status_code=503, detail="未配置 ECOM_MALL_MYSQL_PASSWORD")
        pim = _load("ecom_mall_pim_mod", "mall_pim_mysql.py").MallPimMySQLAdapter(
            host=(os.getenv("ECOM_MALL_MYSQL_HOST") or "127.0.0.1").strip() or "127.0.0.1",
            port=int((os.getenv("ECOM_MALL_MYSQL_PORT") or "3307").strip() or "3307"),
            user=(os.getenv("ECOM_MALL_MYSQL_USER") or "root").strip() or "root",
            password=pw,
            database=(os.getenv("ECOM_MALL_MYSQL_DB") or "mall").strip() or "mall",
        )
        try:
            prod = pim.get_product(req.sku)
        except LookupError as exc:
            return {"status": "blocked", "public_reply": f"已拦截：{exc}", "session_id": req.session_id}
        if prod.publish_status != 1:
            return {
                "status": "blocked",
                "public_reply": f"已拦截：mall 商品「{prod.name}」当前未上架（publish_status={prod.publish_status}），禁止发布推广文案。",
                "session_id": req.session_id,
            }
        res = agent.publish_copy(
            session_id=req.session_id,
            user_id=req.user_id,
            sku=prod.product_sn,
            copy=req.copy_text,
            pim_price_yuan=prod.price_yuan,
            cost_yuan=0.0,
            batch_publish=req.batch_publish,
            confirm_token=req.confirm_token,
        )
        payload = res.to_dict()
        payload["public_reply"] = filter_answer_text(payload["public_reply"], domain="ecommerce-content")
        payload["pim_name"] = prod.name
        payload["pim_price_yuan"] = prod.price_yuan
        return payload

    @router.get("/medusa/products", dependencies=[Depends(_require_admin)])
    def list_medusa_products(limit: int = 20):
        base_url = (os.getenv("MEDUSA_API_URL") or "").strip()
        api_key = (os.getenv("MEDUSA_API_KEY") or "").strip()
        if not base_url or not api_key:
            raise HTTPException(status_code=503, detail="未配置 MEDUSA_API_URL / MEDUSA_API_KEY")
        adapter = _load("medusa_ecom_adapter_mod", "medusa_ecom_adapter.py").MedusaPIMAdapter(base_url, api_key)
        return {"source": "medusajs/medusa", "products": adapter.list_products(limit=limit)}

    return router


def create_app(db_path: Path | str | None = None) -> FastAPI:
    eff_db = Path(db_path) if db_path else HERE / "data" / "ecommerce_content.db"
    eff_db.parent.mkdir(parents=True, exist_ok=True)
    agent = ecom_agent_mod.EcommerceContentAgent(eff_db)

    app = FastAPI(title="Ecommerce Content Agent (Argus Core Powered, Standalone)")
    app.state.agent = agent
    app.include_router(build_router(agent))
    return app


app = create_app()

if __name__ == "__main__":
    import asyncio
    import uvicorn

    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    port = int(os.getenv("ECOM_PORT", "8016"))
    cfg = uvicorn.Config(app, host="127.0.0.1", port=port, loop="none")
    asyncio.run(uvicorn.Server(cfg).serve())
