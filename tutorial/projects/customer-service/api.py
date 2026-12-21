"""独立客服与售后 Agent HTTP API（FastAPI + Argus 通用 EgressGate 流式出口）。

接口清单：
  GET  /cs/health           健康检查（含规则引擎 SHA-256 config_hash）
  GET  /cs/workbench        内置独立 HTML 工作台（实时 SSE 对话 + 审批令牌 + 审计验链）
  POST /cs/chat             多轮客服对话与工具执行（JSON 同步返回，经 filter_answer_text 过滤）
  POST /cs/chat/stream      多轮客服 SSE 流式对话（经 Argus EgressGate 按受众分级放行）
  POST /cs/approvals/issue  签发大额退款一次性审批令牌（仅管理员令牌可调用）
  GET  /cs/tickets          查询转人工工单（仅管理员令牌可调用）
  GET  /cs/audit/verify     校验 SHA-256 哈希链审计日志（仅管理员令牌可调用）
  GET  /cs/rules            查看已加载 YAML 规则集与 config_hash（仅管理员令牌可调用）
"""

from __future__ import annotations

import hmac
import os
import sys
from pathlib import Path
from typing import Iterator, Optional

from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException
from fastapi.responses import HTMLResponse, StreamingResponse
from pydantic import BaseModel, Field

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent.parent.parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from app.api.egress import (  # noqa: E402
    Audience,
    ContentClass,
    EgressGate,
    OutboundItem,
    Transport,
    filter_answer_text,
)
from app.api.events.sse_contract import SSEEventType  # noqa: E402

import audit_trail  # noqa: E402
import plugin as refund_plugin  # noqa: E402
from agent import AgentResponse, CustomerServiceAgent  # noqa: E402

WORKBENCH_HTML_PATH = HERE / "workbench.html"


class ChatRequest(BaseModel):
    session_id: str = Field(..., min_length=1)
    user_id: str = Field(..., min_length=1)
    message: str = Field(..., min_length=1)
    idempotency_key: str = ""
    confirm_token: str = ""
    reason_type: str = "no_reason"


class IssueApprovalRequest(BaseModel):
    order_id: str = Field(..., min_length=1)
    refund_cents: int = Field(..., gt=0)


def _is_valid_admin_token(x_admin_token: Optional[str]) -> bool:
    expected = (os.getenv("CS_ADMIN_TOKEN") or "").strip()
    if not expected or not x_admin_token:
        return False
    return hmac.compare_digest(x_admin_token.strip(), expected)


def _resolve_cs_audience(x_admin_token: Optional[str]) -> Audience:
    """服务端确认受众：只认 CS_ADMIN_TOKEN，严禁采信客户端自报角色头。"""
    return Audience.ADMIN if _is_valid_admin_token(x_admin_token) else Audience.END_USER


def _require_admin(x_admin_token: Optional[str] = Header(default=None, alias="X-Admin-Token")) -> None:
    expected = (os.getenv("CS_ADMIN_TOKEN") or "").strip()
    if not expected:
        raise HTTPException(status_code=503, detail="未配置 CS_ADMIN_TOKEN，管理员接口已关闭")
    if not x_admin_token or not hmac.compare_digest(x_admin_token.strip(), expected):
        raise HTTPException(status_code=403, detail="管理员令牌无效")


def _public_progress_message(node: str) -> str:
    """面向普通客户的自然中文进度文案，不暴露内部节点名或工具函数名。"""
    return {
        "ALIGNER": "正在核实会话信息…",
        "PLANNER": "正在理解您的问题…",
        "EXECUTOR": "正在为您查询相关信息…",
        "HUMAN_APPROVAL": "正在为您安排人工跟进…",
        "REPORTER": "正在整理回复…",
    }.get(str(node or "").upper(), "正在为您处理…")


def iter_egress_sse_frames(res: AgentResponse, *, audience: Audience) -> Iterator[str]:
    """将图执行产生的追踪事件全部交由 Argus ``EgressGate`` 分级放行并渲染为强类型 SSE 帧。"""
    gate = EgressGate(audience=audience, transport=Transport.TYPED_SSE, domain="customer-service")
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


def build_router(agent: CustomerServiceAgent) -> APIRouter:
    """构建可独立运行、也可作为 DomainPlugin 挂载的 FastAPI APIRouter。"""
    router = APIRouter(prefix="/cs", tags=["customer-service"])

    @router.get("/health")
    def health():
        backend = getattr(agent.orders, "backend_name", "sqlite")
        if backend.startswith("mall_mysql"):
            sample_user_id, sample_order_id = "test", "201809130101000001"
        elif backend.startswith("daxpay_postgres"):
            sample_user_id, sample_order_id = "M1999999999999", "DEMO00000001"
        else:
            sample_user_id, sample_order_id = "u1", "ORD-1001"
        return {
            "ok": True,
            "llm_enabled": agent.llm is not None,
            "order_backend": backend,
            "sample_user_id": sample_user_id,
            "sample_order_id": sample_order_id,
            "rule_config_hash": agent.rule_engine.config_hash,
            "policy_count": len(agent.policy_rag.docs),
        }

    @router.get("/workbench", response_class=HTMLResponse)
    def workbench():
        if not WORKBENCH_HTML_PATH.exists():
            raise HTTPException(status_code=404, detail="workbench.html 未找到")
        return HTMLResponse(WORKBENCH_HTML_PATH.read_text(encoding="utf-8"))

    @router.post("/chat")
    def chat(req: ChatRequest):
        res = agent.handle_message(
            session_id=req.session_id,
            user_id=req.user_id,
            message=req.message,
            idempotency_key=req.idempotency_key,
            confirm_token=req.confirm_token,
            reason_type=req.reason_type,
        )
        payload = res.to_dict()
        payload["public_reply"] = filter_answer_text(payload["public_reply"], domain="customer-service")
        return payload

    @router.post("/chat/stream")
    def chat_stream(
        req: ChatRequest,
        x_admin_token: Optional[str] = Header(default=None, alias="X-Admin-Token"),
    ):
        audience = _resolve_cs_audience(x_admin_token)
        res = agent.handle_message(
            session_id=req.session_id,
            user_id=req.user_id,
            message=req.message,
            idempotency_key=req.idempotency_key,
            confirm_token=req.confirm_token,
            reason_type=req.reason_type,
        )
        return StreamingResponse(
            iter_egress_sse_frames(res, audience=audience),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @router.post("/approvals/issue", dependencies=[Depends(_require_admin)])
    def issue_approval(req: IssueApprovalRequest):
        token = refund_plugin.issue_token(agent.db_path, req.order_id, req.refund_cents)
        return {"order_id": req.order_id, "refund_cents": req.refund_cents, "confirm_token": token}

    @router.get("/tickets", dependencies=[Depends(_require_admin)])
    def list_tickets(user_id: Optional[str] = None):
        return {"tickets": agent.tickets.list_tickets(user_id=user_id)}

    @router.get("/audit/verify", dependencies=[Depends(_require_admin)])
    def verify_audit():
        valid, count = audit_trail.verify_audit(agent.db_path)
        return {"valid": valid, "entry_count": count}

    @router.get("/rules", dependencies=[Depends(_require_admin)])
    def list_rules():
        return {
            "config_hash": agent.rule_engine.config_hash,
            "rules": [r.model_dump() for r in agent.rule_engine.list_rules(enabled_only=False)],
        }

    return router


def create_app(db_path: Path | str | None = None, *, seed_demo: bool = False) -> FastAPI:
    eff_db = Path(db_path) if db_path else HERE / "data" / "customer_service.db"
    eff_db.parent.mkdir(parents=True, exist_ok=True)
    agent = CustomerServiceAgent(eff_db)
    if seed_demo and hasattr(agent.orders, "seed_demo_orders"):
        agent.orders.seed_demo_orders()

    app = FastAPI(title="Customer Service Agent (Argus Core Powered, Standalone)")
    app.state.agent = agent
    app.include_router(build_router(agent))
    return app


app = create_app(seed_demo=True)

if __name__ == "__main__":
    import asyncio
    import uvicorn

    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    port = int(os.getenv("CS_PORT", "8010"))
    cfg = uvicorn.Config(app, host="127.0.0.1", port=port, loop="none")
    asyncio.run(uvicorn.Server(cfg).serve())
