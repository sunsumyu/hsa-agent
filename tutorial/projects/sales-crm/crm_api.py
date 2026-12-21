"""独立销售与营销（CRM）Agent HTTP API（FastAPI + Argus 通用 EgressGate 流式出口）。

接口清单：
  GET  /crm/health           健康检查（含规则引擎 SHA-256 config_hash）
  GET  /crm/workbench        内置独立 HTML 工作台（实时 SSE 对话 + 审批令牌 + 报价单 + 审计验链）
  POST /crm/chat             多轮 CRM 对话与工具执行（同步 JSON，经 filter_answer_text 过滤）
  POST /crm/chat/stream      多轮 CRM SSE 流式对话（经 Argus EgressGate 按受众分级放行）
  POST /crm/approvals/issue  签发超权限折扣/群发一次性审批令牌（仅管理员令牌可调用）
  GET  /crm/quotes           查询报价单列表（仅管理员令牌可调用）
  GET  /crm/audit/verify     校验 SHA-256 哈希链审计日志（仅管理员令牌可调用）
  GET  /crm/rules            查看已加载 YAML 规则集与 config_hash（仅管理员令牌可调用）
"""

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

crm_agent_mod = _load("crm_agent_mod", "crm_agent.py")
WORKBENCH_HTML_PATH = HERE / "workbench.html"


class CRMChatRequest(BaseModel):
    session_id: str = Field(..., min_length=1)
    user_id: str = Field(..., min_length=1)
    message: str = Field(..., min_length=1)
    recipients: Optional[List[str]] = None
    confirm_token: str = ""


class CRMApprovalRequest(BaseModel):
    action: str = Field(..., pattern="^(quote|campaign)$")
    subject: str = Field(..., min_length=1)


class Jzo2oQuoteRequest(BaseModel):
    session_id: str = Field(..., min_length=1)
    user_id: str = Field(..., min_length=1)
    provider: str = Field(..., min_length=1, description="JZO2O serve_provider 的 code 或名称（如 机构00）")
    sku: str = "SAAS-STD"
    discount_rate: float = Field(..., gt=0, le=1.0)
    confirm_token: str = ""


def _is_valid_admin_token(x_admin_token: Optional[str]) -> bool:
    expected = (os.getenv("CRM_ADMIN_TOKEN") or "").strip()
    if not expected or not x_admin_token:
        return False
    return hmac.compare_digest(x_admin_token.strip(), expected)


def _resolve_crm_audience(x_admin_token: Optional[str]) -> Audience:
    return Audience.ADMIN if _is_valid_admin_token(x_admin_token) else Audience.END_USER


def _require_admin(x_admin_token: Optional[str] = Header(default=None, alias="X-Admin-Token")) -> None:
    expected = (os.getenv("CRM_ADMIN_TOKEN") or "").strip()
    if not expected:
        raise HTTPException(status_code=503, detail="未配置 CRM_ADMIN_TOKEN，管理员接口已关闭")
    if not x_admin_token or not hmac.compare_digest(x_admin_token.strip(), expected):
        raise HTTPException(status_code=403, detail="管理员令牌无效")


def _public_progress_message(node: str) -> str:
    """面向普通客户的自然中文进度文案，不暴露内部节点名或工具函数名。"""
    return {
        "ALIGNER": "正在核实会话信息…",
        "PLANNER": "正在理解您的需求…",
        "EXECUTOR": "正在为您查询相关信息…",
        "HUMAN_APPROVAL": "正在为您安排人工跟进…",
        "REPORTER": "正在整理回复…",
    }.get(str(node or "").upper(), "正在为您处理…")


def iter_crm_sse_frames(res, *, audience: Audience) -> Iterator[str]:
    """将 CRM 图执行追踪事件统一交由 Argus ``EgressGate`` 分级放行与渲染。"""
    gate = EgressGate(audience=audience, transport=Transport.TYPED_SSE, domain="sales-crm")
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
    router = APIRouter(prefix="/crm", tags=["sales-crm"])

    @router.get("/health")
    def health():
        return {
            "ok": True,
            "llm_enabled": agent.llm is not None,
            "rule_config_hash": agent.rule_engine.config_hash,
            "playbook_count": len(agent.playbook_rag.docs),
        }

    @router.get("/workbench", response_class=HTMLResponse)
    def workbench():
        if not WORKBENCH_HTML_PATH.exists():
            raise HTTPException(status_code=404, detail="workbench.html 未找到")
        return HTMLResponse(WORKBENCH_HTML_PATH.read_text(encoding="utf-8"))

    @router.post("/chat")
    def chat(req: CRMChatRequest):
        res = agent.handle_message(
            session_id=req.session_id,
            user_id=req.user_id,
            message=req.message,
            recipients=req.recipients,
            confirm_token=req.confirm_token,
        )
        payload = res.to_dict()
        payload["public_reply"] = filter_answer_text(payload["public_reply"], domain="sales-crm")
        return payload

    @router.post("/chat/stream")
    def chat_stream(
        req: CRMChatRequest,
        x_admin_token: Optional[str] = Header(default=None, alias="X-Admin-Token"),
    ):
        audience = _resolve_crm_audience(x_admin_token)
        res = agent.handle_message(
            session_id=req.session_id,
            user_id=req.user_id,
            message=req.message,
            recipients=req.recipients,
            confirm_token=req.confirm_token,
        )
        return StreamingResponse(
            iter_crm_sse_frames(res, audience=audience),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @router.post("/approvals/issue", dependencies=[Depends(_require_admin)])
    def issue_approval(req: CRMApprovalRequest):
        tok = agent.store.issue_token(req.action, req.subject)
        return {"action": req.action, "subject": req.subject, "confirm_token": tok}

    @router.get("/quotes", dependencies=[Depends(_require_admin)])
    def list_quotes():
        return {"quotes": agent.store.list_quotes()}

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

    @router.get("/mall/members")
    def list_mall_members(limit: int = 20):
        pw = (os.getenv("CRM_MALL_MYSQL_PASSWORD") or "").strip()
        if not pw:
            raise HTTPException(status_code=503, detail="未配置 CRM_MALL_MYSQL_PASSWORD")
        mod = _load("crm_mall_mysql_mod", "mall_crm_mysql.py")
        members = mod.list_mall_members(
            host=(os.getenv("CRM_MALL_MYSQL_HOST") or "127.0.0.1").strip() or "127.0.0.1",
            port=int((os.getenv("CRM_MALL_MYSQL_PORT") or "3307").strip() or "3307"),
            user=(os.getenv("CRM_MALL_MYSQL_USER") or "root").strip() or "root",
            password=pw,
            database=(os.getenv("CRM_MALL_MYSQL_DB") or "mall").strip() or "mall",
            limit=limit,
        )
        return {"source": "macrozheng/mall(mysql)", "members": members}

    @router.get("/jzo2o/providers")
    def list_jzo2o_providers():
        pg_uri = (os.getenv("CRM_JZO2O_PG_URI") or os.getenv("POSTGRES_URI") or "").strip()
        if not pg_uri:
            raise HTTPException(status_code=503, detail="未配置 CRM_JZO2O_PG_URI 或 POSTGRES_URI")
        schema = (os.getenv("CRM_JZO2O_PG_SCHEMA") or "jzo2o_demo").strip() or "jzo2o_demo"
        adapter = _load("crm_jzo2o_pg_mod", "jzo2o_crm_pg.py").Jzo2oCrmPostgresAdapter(pg_uri, schema=schema)
        return {"schema": schema, "providers": adapter.list_providers()}

    @router.post("/jzo2o/quote")
    def quote_jzo2o_provider(req: Jzo2oQuoteRequest):
        pg_uri = (os.getenv("CRM_JZO2O_PG_URI") or os.getenv("POSTGRES_URI") or "").strip()
        if not pg_uri:
            raise HTTPException(status_code=503, detail="未配置 CRM_JZO2O_PG_URI 或 POSTGRES_URI")
        schema = (os.getenv("CRM_JZO2O_PG_SCHEMA") or "jzo2o_demo").strip() or "jzo2o_demo"
        adapter = _load("crm_jzo2o_pg_mod", "jzo2o_crm_pg.py").Jzo2oCrmPostgresAdapter(pg_uri, schema=schema)
        try:
            prov = adapter.get_provider(req.provider)
        except LookupError as exc:
            return {"status": "blocked", "public_reply": f"已拦截：{exc}", "session_id": req.session_id}
        if prov.status != 0:
            h = agent.store.record_audit(req.user_id, "jzo2o_quote", "blocked", f"provider={prov.name};frozen")
            return {
                "status": "blocked",
                "public_reply": f"已拦截：JZO2O 合作方「{prov.name}」当前处于冻结状态（status={prov.status}），禁止出具报价。",
                "session_id": req.session_id,
                "audit_hash": h,
            }
        try:
            item = agent.store.get_catalog_item(req.sku.upper())
        except LookupError as exc:
            return {"status": "blocked", "public_reply": f"已拦截：{exc}", "session_id": req.session_id}

        gate = agent.graph.quote_gate.evaluate(
            {
                "list_price_cents": item["list_price_cents"],
                "discount_rate": req.discount_rate,
                "cost_floor_cents": item["cost_floor_cents"],
                "director_approved": False,
            }
        )
        if not gate.passed:
            need_human = bool(gate.details.get("need_human", False))
            if need_human and req.confirm_token:
                ok, reason = agent.store.consume_token(
                    req.confirm_token, "quote", f"{prov.code}:{req.sku.upper()}:{req.discount_rate:.2f}"
                )
                if not ok:
                    return {"status": "blocked", "public_reply": f"已拦截：{reason}", "session_id": req.session_id}
                gate = agent.graph.quote_gate.evaluate(
                    {
                        "list_price_cents": item["list_price_cents"],
                        "discount_rate": req.discount_rate,
                        "cost_floor_cents": item["cost_floor_cents"],
                        "director_approved": True,
                    }
                )
            else:
                st = "pending_human" if need_human else "blocked"
                h = agent.store.record_audit(req.user_id, "jzo2o_quote", st, f"provider={prov.code};disc={req.discount_rate}")
                return {
                    "status": st,
                    "public_reply": str(gate.reason),
                    "session_id": req.session_id,
                    "provider_name": prov.name,
                    "masked_phone": prov.masked_phone,
                    "audit_hash": h,
                }

        quote_cents = int(gate.details.get("quote_cents") or int(round(item["list_price_cents"] * req.discount_rate)))
        qid = agent.store.save_quote(prov.code, req.user_id, req.sku.upper(), 1, req.discount_rate, quote_cents, "draft")
        reply = filter_answer_text(
            f"已为 JZO2O 合作方 {prov.name}（联系 {prov.masked_phone}）生成 {req.sku.upper()} 报价 {quote_cents / 100:.2f} 元（默认草稿）。",
            domain="sales-crm",
        )
        h = agent.store.record_audit(req.user_id, "jzo2o_quote", "done", f"provider={prov.code};quote={qid}")
        return {
            "status": "done",
            "quote_id": qid,
            "quote_cents": quote_cents,
            "provider_name": prov.name,
            "masked_phone": prov.masked_phone,
            "public_reply": reply,
            "audit_hash": h,
        }

    @router.get("/twenty/opportunities", dependencies=[Depends(_require_admin)])
    def list_twenty_opportunities(limit: int = 20):
        base_url = (os.getenv("TWENTY_API_URL") or "").strip()
        api_key = (os.getenv("TWENTY_API_KEY") or "").strip()
        if not base_url or not api_key:
            raise HTTPException(status_code=503, detail="未配置 TWENTY_API_URL / TWENTY_API_KEY")
        adapter = _load("twenty_crm_adapter_mod", "twenty_crm_adapter.py").TwentyCRMAdapter(base_url, api_key)
        return {"source": "twentyhq/twenty", "opportunities": adapter.list_opportunities(limit=limit)}

    return router


def create_app(db_path: Path | str | None = None, *, seed_demo: bool = False) -> FastAPI:
    eff_db = Path(db_path) if db_path else HERE / "data" / "sales_crm.db"
    eff_db.parent.mkdir(parents=True, exist_ok=True)
    agent = crm_agent_mod.SalesCRMAgent(eff_db)
    if seed_demo:
        agent.store.seed_demo_data()

    app = FastAPI(title="Sales CRM Agent (Argus Core Powered, Standalone)")
    app.state.agent = agent
    app.include_router(build_router(agent))
    return app


app = create_app(seed_demo=True)

if __name__ == "__main__":
    import asyncio
    import uvicorn

    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    port = int(os.getenv("CRM_PORT", "8011"))
    cfg = uvicorn.Config(app, host="127.0.0.1", port=port, loop="none")
    asyncio.run(uvicorn.Server(cfg).serve())
