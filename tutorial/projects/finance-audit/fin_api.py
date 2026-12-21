"""独立财务与审计 Agent HTTP API（FastAPI + Argus 通用 EgressGate 流式出口）。

接口清单：
  GET  /fin/health           健康检查（含规则引擎 SHA-256 config_hash）
  GET  /fin/workbench        内置独立 HTML 工作台（SSE 对账 + 批次审批 + 审计验链 + 规则查看）
  POST /fin/chat             多轮财务对账与制度问答（同步 JSON，经 filter_answer_text 过滤）
  POST /fin/chat/stream      多轮财务 SSE 流式对话（经 Argus EgressGate 按受众分级放行）
  POST /fin/approvals/issue  签发待复核批次一次性审批令牌（仅管理员令牌可调用）
  GET  /fin/audit/verify     校验 SHA-256 哈希链审计日志（仅管理员令牌可调用）
  GET  /fin/rules            查看已加载 YAML 规则集与 config_hash（仅管理员令牌可调用）
"""

from __future__ import annotations

import hmac
import importlib.util
import os
import sys
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional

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

fin_agent_mod = _load("fin_agent_mod", "fin_agent.py")
fin_audit_log = _load("finance_audit_log", "audit_log.py")
WORKBENCH_HTML_PATH = HERE / "workbench.html"


class FinChatRequest(BaseModel):
    session_id: str = Field(..., min_length=1)
    user_id: str = Field(..., min_length=1)
    message: str = ""
    batch_id: str = ""
    rows: Optional[List[Dict[str, Any]]] = None
    confirm_token: str = ""


class FinApprovalRequest(BaseModel):
    batch_id: str = Field(..., min_length=1)


def _is_valid_admin_token(x_admin_token: Optional[str]) -> bool:
    expected = (os.getenv("FIN_ADMIN_TOKEN") or "").strip()
    if not expected or not x_admin_token:
        return False
    return hmac.compare_digest(x_admin_token.strip(), expected)


def _resolve_fin_audience(x_admin_token: Optional[str]) -> Audience:
    return Audience.ADMIN if _is_valid_admin_token(x_admin_token) else Audience.END_USER


def _require_admin(x_admin_token: Optional[str] = Header(default=None, alias="X-Admin-Token")) -> None:
    expected = (os.getenv("FIN_ADMIN_TOKEN") or "").strip()
    if not expected:
        raise HTTPException(status_code=503, detail="未配置 FIN_ADMIN_TOKEN，管理员接口已关闭")
    if not x_admin_token or not hmac.compare_digest(x_admin_token.strip(), expected):
        raise HTTPException(status_code=403, detail="管理员令牌无效")


def _public_progress_message(node: str) -> str:
    """面向普通用户的自然中文进度文案，不暴露内部节点名或工具函数名。"""
    return {
        "ALIGNER": "正在核实会话信息…",
        "PLANNER": "正在理解您的财务咨询…",
        "EXECUTOR": "正在核对规则与账目…",
        "HUMAN_APPROVAL": "正在提交人工复核…",
        "REPORTER": "正在整理回复…",
    }.get(str(node or "").upper(), "正在为您处理…")


def iter_fin_sse_frames(res, *, audience: Audience) -> Iterator[str]:
    gate = EgressGate(audience=audience, transport=Transport.TYPED_SSE, domain="finance-audit")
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
    router = APIRouter(prefix="/fin", tags=["finance-audit"])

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

    @router.post("/chat")
    def chat(req: FinChatRequest):
        res = agent.handle_message(
            session_id=req.session_id,
            user_id=req.user_id,
            message=req.message,
            batch_id=req.batch_id,
            rows=req.rows,
            confirm_token=req.confirm_token,
        )
        payload = res.to_dict()
        payload["public_reply"] = filter_answer_text(payload["public_reply"], domain="finance-audit")
        return payload

    @router.post("/chat/stream")
    def chat_stream(
        req: FinChatRequest,
        x_admin_token: Optional[str] = Header(default=None, alias="X-Admin-Token"),
    ):
        audience = _resolve_fin_audience(x_admin_token)
        res = agent.handle_message(
            session_id=req.session_id,
            user_id=req.user_id,
            message=req.message,
            batch_id=req.batch_id,
            rows=req.rows,
            confirm_token=req.confirm_token,
        )
        return StreamingResponse(
            iter_fin_sse_frames(res, audience=audience),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @router.post("/approvals/issue", dependencies=[Depends(_require_admin)])
    def issue_approval(req: FinApprovalRequest):
        tok = fin_agent_mod.issue_batch_token(agent.db_path, req.batch_id)
        return {"batch_id": req.batch_id, "confirm_token": tok}

    @router.get("/audit/verify", dependencies=[Depends(_require_admin)])
    def verify_audit():
        valid, count = fin_audit_log.verify_audit_chain(agent.db_path)
        return {"valid": valid, "entry_count": count}

    @router.get("/rules", dependencies=[Depends(_require_admin)])
    def list_rules():
        return {
            "config_hash": agent.rule_engine.config_hash,
            "rules": [r.model_dump() for r in agent.rule_engine.list_rules(enabled_only=False)],
        }

    @router.get("/daxpay/reconcile", dependencies=[Depends(_require_admin)])
    def reconcile_daxpay():
        pg_uri = (os.getenv("FIN_DAXPAY_PG_URI") or os.getenv("POSTGRES_URI") or "").strip()
        if not pg_uri:
            raise HTTPException(status_code=503, detail="未配置 FIN_DAXPAY_PG_URI 或 POSTGRES_URI")
        schema = (os.getenv("FIN_DAXPAY_PG_SCHEMA") or "dax_pay_demo").strip() or "dax_pay_demo"
        reconciler = _load("fin_daxpay_reconcile_mod", "daxpay_reconcile_pg.py")
        res = reconciler.reconcile_daxpay_schema(pg_uri, schema=schema)
        h = fin_audit_log.append_audit_entry(agent.db_path, f"daxpay:{schema}", res["status"], res["public_reply"])
        res["audit_hash"] = h
        return res

    @router.get("/mall/reconcile", dependencies=[Depends(_require_admin)])
    def reconcile_mall():
        pw = (os.getenv("FIN_MALL_MYSQL_PASSWORD") or "").strip()
        if not pw:
            raise HTTPException(status_code=503, detail="未配置 FIN_MALL_MYSQL_PASSWORD")
        mod = _load("fin_mall_reconcile_mod", "mall_reconcile_mysql.py")
        res = mod.reconcile_mall_mysql(
            host=(os.getenv("FIN_MALL_MYSQL_HOST") or "127.0.0.1").strip() or "127.0.0.1",
            port=int((os.getenv("FIN_MALL_MYSQL_PORT") or "3307").strip() or "3307"),
            user=(os.getenv("FIN_MALL_MYSQL_USER") or "root").strip() or "root",
            password=pw,
            database=(os.getenv("FIN_MALL_MYSQL_DB") or "mall").strip() or "mall",
        )
        h = fin_audit_log.append_audit_entry(agent.db_path, "mall:mysql", res["status"], res["public_reply"])
        res["audit_hash"] = h
        return res

    @router.get("/tradingagents/audit", dependencies=[Depends(_require_admin)])
    def audit_tradingagents(sample_limit: int = 200):
        ta_mod = _load("fin_ta_audit_mod", "tradingagents_audit_pg.py")
        ta_uri = (os.getenv("TA_PG_URI") or "").strip()
        if not ta_uri:
            base = (os.getenv("POSTGRES_URI") or "").strip()
            if not base:
                raise HTTPException(status_code=503, detail="未配置 TA_PG_URI 或 POSTGRES_URI")
            ta_uri = ta_mod.derive_tradingagents_uri(base)
        res = ta_mod.audit_tradingagents_readonly(ta_uri, sample_limit=sample_limit)
        h = fin_audit_log.append_audit_entry(agent.db_path, "tradingagents:readonly", res["status"], res["public_reply"])
        res["audit_hash"] = h
        return res

    return router


def create_app(db_path: Path | str | None = None) -> FastAPI:
    eff_db = Path(db_path) if db_path else HERE / "data" / "finance_audit.db"
    eff_db.parent.mkdir(parents=True, exist_ok=True)
    agent = fin_agent_mod.FinanceAuditAgent(eff_db)

    app = FastAPI(title="Finance Audit Agent (Argus Core Powered, Standalone)")
    app.state.agent = agent
    app.include_router(build_router(agent))
    return app


app = create_app()

if __name__ == "__main__":
    import asyncio
    import uvicorn

    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    port = int(os.getenv("FIN_PORT", "8013"))
    cfg = uvicorn.Config(app, host="127.0.0.1", port=port, loop="none")
    asyncio.run(uvicorn.Server(cfg).serve())
