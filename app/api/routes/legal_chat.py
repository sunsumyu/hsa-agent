"""
app/routes/legal_chat.py
========================
法律多轮辩法智能体流式对话路由 (FastAPI SSE Endpoint)
提供案情研判、争议焦点对抗、神经符号门禁校验与心证意见书流式输出。
"""

import json
import os
from typing import Optional, List, Dict, Any, AsyncGenerator, Literal, Tuple
from fastapi import APIRouter, BackgroundTasks, File, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field
from loguru import logger

from app.api.legal_stream_coordinator import _record_legal_session_turn
from app.core.memory.history import history_manager
from domains.legal.documents.cross_doc_auditor import CrossDocInput, audit_cross_documents
from domains.legal.documents.document_parser import (
    extract_document_with_metadata,
    parse_legal_text_document,
)
from domains.legal.documents.redline_exporter import (
    RedlineEdit,
    analyze_contract_redlines,
    build_redline_docx,
)
from domains.legal.gates.legal_calculators import (
    calculate_delay_execution_interest,
    calculate_labor_compensation,
    calculate_litigation_fee,
    calculate_segmented_lpr_interest,
)
from domains.legal.graph import build_legal_graph
from domains.legal.registry.playbook_registry import PlaybookRule, playbook_registry
from domains.legal.security.audit_trail import legal_audit_trail
from domains.legal.security.case_isolation import (
    LegalAuthError,
    LegalEthicalWallError,
    build_scoped_thread_id,
    verify_case_access,
    verify_legal_api_auth,
)
from domains.legal.state.case_state import LegalCaseState

router = APIRouter(prefix="/legal", tags=["Legal Agent"])

class LegalChatRequest(BaseModel):
    thread_id: str = Field(default="legal-session-001", description="多轮会话唯一标识")
    message: str = Field(..., description="案情描述、补充证据或当事人针对争议焦点的抗辩发言")
    cause_of_action: str = Field(default="民间借贷纠纷", description="案由名称")
    active_focus_id: Optional[str] = Field(default=None, description="定向钻取的争议焦点ID")
    enable_hitl: bool = Field(default=False, description="是否启用缺证挂起人工补证(HITL)")

def _log_legal_audit(action: str, *, tenant_id: Optional[str] = None, user_id: Optional[str] = None,
                     session_id: str = "", cause: str = "", status: str = "OK", detail: str = "") -> None:
    try:
        legal_audit_trail.record(
            action=action, tenant_id=tenant_id, user_id=user_id, session_id=session_id,
            cause_of_action=cause, status=status, detail=detail,
        )
    except Exception as exc:
        logger.debug(f"[LegalAuditTrail] 记录跳过: {exc}")


def _enforce_legal_request_guard(
    request: Request,
    *,
    session_id: Optional[str] = None,
) -> Tuple[Optional[str], Optional[str]]:
    """执行 API 令牌鉴权与案件伦理墙校验，返回 (tenant_id, user_id)。"""
    headers = getattr(request, "headers", None)
    tenant_id = headers.get("X-Tenant-Id") if headers else None
    user_id = headers.get("X-User-Id") if headers else None
    try:
        verify_legal_api_auth(headers)
    except LegalAuthError as exc:
        _log_legal_audit("AUTH_GUARD", tenant_id=tenant_id, user_id=user_id, session_id=session_id or "", status="DENIED", detail=str(exc))
        raise HTTPException(status_code=401, detail=str(exc)) from exc

    if session_id:
        try:
            verify_case_access(session_id, tenant_id=tenant_id, user_id=user_id)
        except LegalEthicalWallError as exc:
            _log_legal_audit("ETHICAL_WALL", tenant_id=tenant_id, user_id=user_id, session_id=session_id, status="DENIED", detail=str(exc))
            raise HTTPException(status_code=403, detail=str(exc)) from exc
    return tenant_id, user_id


def _persist_legal_chat_turn(
    thread_id: str,
    message: str,
    final_disposition: str,
    summaries: List[str],
    background_tasks: Optional[BackgroundTasks],
    user_id: Optional[str] = None,
) -> None:
    """Persist legal chat endpoint turn to HistoryManager and SessionStore."""
    ai_reply = final_disposition or "\n".join(s for s in summaries if s)
    try:
        history_manager.save_turn(thread_id, message, ai_reply)
        _record_legal_session_turn(
            thread_id, message, ai_reply, background_tasks=background_tasks, user_id=user_id
        )
    except Exception as exc:
        logger.warning(f"[LegalChatRoute] 会话历史保存失败 [Thread: {thread_id}]: {exc}")

def _build_legal_node_payload(
    node_name: str,
    node_output: Dict[str, Any],
    summaries: List[str],
) -> Tuple[Dict[str, Any], Optional[str]]:
    """Build streamed JSON payload for one legal graph node and capture disposition/summary."""
    payload: Dict[str, Any] = {
        "node": node_name,
        "step": node_output.get("current_step", node_name),
        "error_log": node_output.get("error_log"),
    }
    disposition: Optional[str] = None
    if node_name == "ALIGNER":
        facts = [f.narrative if hasattr(f, "narrative") else f.get("narrative") for f in node_output.get("case_facts", [])]
        evidence = [e.title if hasattr(e, "title") else e.get("title") for e in node_output.get("evidence_items", [])]
        payload["summary"] = f"已提取客观事实 {len(facts)} 项，证据凭证 {len(evidence)} 项"
        payload["evidence"] = evidence
        summaries.append(payload["summary"])
    elif node_name == "PLANNER":
        foci = node_output.get("dispute_foci", [])
        payload["summary"] = f"锁定核心争议焦点 {len(foci)} 项"
        payload["foci"] = [f.issue_statement if hasattr(f, "issue_statement") else f.get("issue_statement") for f in foci]
        summaries.append(payload["summary"])
    elif node_name == "DIALECTIC":
        turns = node_output.get("dialectic_history", [])
        if turns:
            latest = turns[-1]
            payload["dialectic"] = {
                "focus_id": latest.target_focus_id if hasattr(latest, "target_focus_id") else latest.get("target_focus_id"),
                "counter_strategy": latest.counter_strategy if hasattr(latest, "counter_strategy") else latest.get("counter_strategy"),
            }
    elif node_name == "GATE":
        passed = node_output.get("current_step") == "GATE_PASS"
        payload["gate_passed"] = passed
        if not passed:
            payload["warning"] = node_output.get("error_log")
    elif node_name == "REPORTER":
        disposition = str(node_output.get("final_disposition") or "")
        payload["final_disposition"] = disposition
    return payload, disposition


async def legal_stream_generator(
    req: LegalChatRequest,
    background_tasks: Optional[BackgroundTasks] = None,
    user_id: Optional[str] = None,
    checkpointer: Optional[Any] = None,
    tenant_id: Optional[str] = None,
) -> AsyncGenerator[str, None]:
    """流式执行图并逐节点 yield 事件"""
    graph = build_legal_graph(checkpointer=checkpointer, enable_hitl=req.enable_hitl)
    scoped_tid = build_scoped_thread_id(req.thread_id, tenant_id=tenant_id, user_id=user_id)
    initial_state: LegalCaseState = {
        "thread_id": req.thread_id,
        "messages": [],
        "metadata": {"cause": req.cause_of_action, "user_question": req.message},
        "current_step": "INIT",
        "error_log": None,
        "retry_count": 0,
        "is_awaiting_human": False,
        "case_facts": [],
        "evidence_items": [],
        "dispute_foci": [],
        "active_focus_id": req.active_focus_id,
        "dialectic_history": [],
        "final_disposition": None,
    }

    final_disposition = ""
    summaries: List[str] = []
    config = {"configurable": {"thread_id": scoped_tid}}
    try:
        async for event in graph.astream(initial_state, config):
            for node_name, node_output in event.items():
                payload, disp = _build_legal_node_payload(node_name, node_output, summaries)
                if disp is not None:
                    final_disposition = disp
                yield f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"

        _persist_legal_chat_turn(
            req.thread_id, req.message, final_disposition, summaries, background_tasks, user_id=user_id
        )
        yield "data: [DONE]\n\n"
    except Exception as e:
        logger.exception("Legal Agent 流式推演异常")
        yield f"data: {json.dumps({'error': str(e), 'node': 'SYSTEM_EXCEPTION'}, ensure_ascii=False)}\n\n"

@router.post("/chat")
async def legal_chat_endpoint(req: LegalChatRequest, background_tasks: BackgroundTasks, request: Request):
    """法律辩法多轮流式对话接口"""
    from app.api.stream_replay_buffer import stream_replay_buffer

    tenant_id, user_id = _enforce_legal_request_guard(request, session_id=req.thread_id)
    app_state = getattr(getattr(request, "app", None), "state", None)
    checkpointer = getattr(app_state, "saver", None)
    if checkpointer is None:
        from app.api.legal_stream_coordinator import legal_stream_coordinator

        checkpointer = legal_stream_coordinator._checkpointer
    source_gen = legal_stream_generator(
        req,
        background_tasks=background_tasks,
        user_id=user_id,
        checkpointer=checkpointer,
        tenant_id=tenant_id,
    )
    handle = stream_replay_buffer.start_stream(
        source_gen,
        session_id=req.thread_id,
        tenant_id=tenant_id,
        user_id=user_id,
        domain="legal",
    )
    return StreamingResponse(
        stream_replay_buffer.subscribe(
            handle.stream_id,
            tenant_id=tenant_id,
            user_id=user_id,
        ),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "Content-Type": "text/event-stream; charset=utf-8",
            "X-Stream-Id": handle.stream_id,
        },
    )

from domains.legal.registry.statute_registry import statute_registry
from domains.legal.registry.precedent_registry import precedent_registry

@router.get("/statutes")
async def get_statutes(query: Optional[str] = None, cause: Optional[str] = None):
    """检索民商事法条与法定证明要件知识库"""
    results = []
    for cause_name, schema in statute_registry._cache.items():
        if cause and cause != "全部" and cause not in cause_name:
            continue
        
        filtered_laws = schema.governing_laws
        filtered_elements = schema.essential_elements
        
        if query:
            q = query.strip().lower()
            filtered_laws = [
                law for law in schema.governing_laws
                if q in law.name.lower() or q in law.article.lower() or q in law.title.lower() or q in cause_name.lower()
            ]
            filtered_elements = [
                el for el in schema.essential_elements
                if q in el.name.lower() or any(q in ev.lower() for ev in el.accepted_evidence_types) or q in cause_name.lower()
            ]
            if not filtered_laws and not filtered_elements:
                continue
                
        results.append({
            "cause_of_action": cause_name,
            "governing_laws": [l.model_dump() for l in filtered_laws],
            "essential_elements": [e.model_dump() for e in filtered_elements]
        })
    return {"statutes": results}

@router.get("/precedents")
async def get_precedents(query: Optional[str] = None, cause: Optional[str] = None):
    """检索最高人民法院指导案例与民商事司法裁判要旨知识库"""
    results = []
    for case in precedent_registry._cases:
        if cause and cause != "全部" and cause not in case.cause_of_action:
            continue
        if query:
            q = query.strip().lower()
            matched = (
                q in case.case_name.lower()
                or q in case.case_number.lower()
                or q in case.cause_of_action.lower()
                or q in case.key_facts.lower()
                or q in case.referee_summary.lower()
                or q in case.application_rule.lower()
                or any(q in kw.lower() for kw in case.keywords)
            )
            if not matched:
                continue
        results.append(case.model_dump())
    return {"precedents": results}


class DocumentParseRequest(BaseModel):
    filename: str = Field(..., description="文书或凭证文件名")
    content: Optional[str] = Field(default=None, description="文本文书、OCR文本或证据说明")
    doc_type: Optional[str] = Field(default="auto", description="文书类型: iou/bank_slip/wechat/delivery/judgment/auto")


class RedlineExportRequest(BaseModel):
    title: str = Field(default="民商事合同审查修订稿", description="导出文档标题")
    contract_text: str = Field(..., description="待审校并生成 Word 修订批注的合同正文")
    edits: Optional[List[RedlineEdit]] = Field(default=None, description="可选外部修订条目列表，未传则自动执行确定性红线排查")


@router.post("/parse-document")
async def parse_legal_document(req: DocumentParseRequest):
    """多模态法律文书与涉案证据凭证结构化解析与法定三性评级"""
    return parse_legal_text_document(req.filename, req.content).model_dump()


@router.post("/parse-file")
async def parse_legal_uploaded_file(request: Request, file: UploadFile = File(...)):
    """真实二进制法律文书解析接口（支持 PDF / 扫描件OCR / 图像 / DOCX / TXT 提取与条款切片）"""
    tenant_id, user_id = _enforce_legal_request_guard(request)
    filename = file.filename or "uploaded_document.txt"
    data = await file.read()
    try:
        extracted_text, page_count, ocr_meta = extract_document_with_metadata(filename, data)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    _log_legal_audit("PARSE_FILE", tenant_id=tenant_id, user_id=user_id, detail=f"{filename} ({page_count}p, ocr={bool(ocr_meta.get('ocr_used'))})")
    return parse_legal_text_document(
        filename,
        extracted_text,
        page_count=page_count,
        ocr_used=bool(ocr_meta.get("ocr_used")),
        ocr_confidence=ocr_meta.get("ocr_confidence"),
        ocr_warning=ocr_meta.get("ocr_warning"),
    ).model_dump()


@router.post("/export-redline")
async def export_contract_redline(req: RedlineExportRequest, request: Request):
    """导出带原生 Word 修订追踪 (<w:del>/<w:ins>) 与批注的 .docx 文件"""
    tenant_id, user_id = _enforce_legal_request_guard(request)
    edits = req.edits if req.edits is not None else analyze_contract_redlines(req.contract_text)
    docx_bytes = build_redline_docx(req.title, req.contract_text, edits)
    _log_legal_audit("EXPORT_REDLINE", tenant_id=tenant_id, user_id=user_id, detail=f"{req.title} ({len(edits)} edits)")
    return Response(
        content=docx_bytes,
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={"Content-Disposition": 'attachment; filename="contract_redline.docx"'},
    )


class LegalCalculateRequest(BaseModel):
    calc_type: Literal["litigation_fee", "segmented_lpr", "delay_interest", "labor_compensation"]
    amount: Optional[float] = Field(default=None, description="诉讼标的额或本金(元)")
    principal: Optional[float] = Field(default=None, description="本金别名(元)")
    summary_procedure: bool = Field(default=False, description="是否适用简易程序减半收取受理费")
    start_date: Optional[str] = Field(default=None, description="计息起算日期 YYYY-MM-DD")
    end_date: Optional[str] = Field(default=None, description="计息截止日期 YYYY-MM-DD")
    multiplier: float = Field(default=1.0, description="LPR 倍数（默认 1.0，上限 4.0）")
    monthly_salary: Optional[float] = Field(default=None, description="劳动者月平均工资(元)")
    tenure_months: Optional[int] = Field(default=None, description="累计工作月数")
    local_avg_salary: Optional[float] = Field(default=None, description="当地上年度职工月平均工资(元)")
    unsigned_months: int = Field(default=0, description="未签订书面劳动合同累计月数")


@router.post("/calculate")
async def calculate_legal_metrics(req: LegalCalculateRequest, request: Request):
    """确定性法庭司法定量计算接口（受理费/保全费/分段LPR/迟延履行利息/劳动赔偿金）"""
    _enforce_legal_request_guard(request)
    eff_amt = req.amount if req.amount is not None else req.principal
    try:
        if req.calc_type == "litigation_fee":
            if eff_amt is None:
                raise ValueError("litigation_fee 计算需要提供 amount 或 principal")
            return calculate_litigation_fee(eff_amt, summary_procedure=req.summary_procedure).model_dump()
        if req.calc_type == "segmented_lpr":
            if eff_amt is None or not req.start_date or not req.end_date:
                raise ValueError("segmented_lpr 计算需要提供 principal/amount、start_date 与 end_date")
            return calculate_segmented_lpr_interest(
                eff_amt, req.start_date, req.end_date, multiplier=req.multiplier
            ).model_dump()
        if req.calc_type == "delay_interest":
            if eff_amt is None or not req.start_date or not req.end_date:
                raise ValueError("delay_interest 计算需要提供 principal/amount、start_date 与 end_date")
            return calculate_delay_execution_interest(eff_amt, req.start_date, req.end_date).model_dump()
        if req.monthly_salary is None or req.tenure_months is None:
            raise ValueError("labor_compensation 计算需要提供 monthly_salary 与 tenure_months")
        return calculate_labor_compensation(
            req.monthly_salary,
            req.tenure_months,
            local_avg_salary=req.local_avg_salary,
            unsigned_months=req.unsigned_months,
        ).model_dump()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/playbooks")
async def list_legal_playbooks(request: Request, enabled_only: bool = False):
    """查看机构级合同审校 Playbook 规则列表"""
    _enforce_legal_request_guard(request)
    return {"rules": [r.model_dump() for r in playbook_registry.list_rules(enabled_only=enabled_only)]}


@router.get("/workbench")
async def get_legal_workbench_page():
    """提供轻量自包含法律智能体实务工作台界面"""
    repo_root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
    page_path = os.path.join(repo_root, "html", "legal_workbench.html")
    if not os.path.exists(page_path):
        raise HTTPException(status_code=404, detail="法律工作台页面文件未找到")
    return FileResponse(page_path, media_type="text/html; charset=utf-8")


class CrossCheckRequest(BaseModel):
    cause_of_action: str = Field(default="民间借贷纠纷", description="涉案案由")
    documents: List[CrossDocInput] = Field(..., description="待交叉审计的多份证据文书列表")


@router.post("/cross-check")
async def cross_check_legal_documents(req: CrossCheckRequest, request: Request):
    """多文档交叉证据矛盾排查与法定构成要件覆盖率审计"""
    tenant_id, user_id = _enforce_legal_request_guard(request)
    res = audit_cross_documents(req.documents, cause_of_action=req.cause_of_action)
    _log_legal_audit("CROSS_CHECK", tenant_id=tenant_id, user_id=user_id, cause=req.cause_of_action, detail=res.risk_summary)
    return res.model_dump()


@router.get("/audit-trail")
async def get_legal_audit_trail(request: Request, limit: int = 50):
    """检索当前租户与用户的防篡改合规审计日志并验证 SHA-256 哈希链"""
    tenant_id, user_id = _enforce_legal_request_guard(request)
    eff_tenant = (tenant_id or "").strip() or "default"
    eff_user = (user_id or "").strip() or "default"
    entries = legal_audit_trail.query(tenant_id=eff_tenant, user_id=eff_user, limit=limit)
    verification = legal_audit_trail.verify_chain()
    return {
        "entries": [e.model_dump() for e in entries],
        "chain_verification": verification.model_dump(),
    }


@router.post("/playbooks")
async def upsert_legal_playbook(rule: PlaybookRule, request: Request):
    """新增机构级 Playbook 审校规则（经过经验防投毒硬门禁校验）"""
    tenant_id, user_id = _enforce_legal_request_guard(request)
    try:
        saved = playbook_registry.add_rule(rule)
    except ValueError as exc:
        _log_legal_audit("PLAYBOOK_UPSERT", tenant_id=tenant_id, user_id=user_id, status="REJECTED", detail=str(exc))
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    _log_legal_audit("PLAYBOOK_UPSERT", tenant_id=tenant_id, user_id=user_id, detail=f"added {saved.rule_id}")
    return {"rule": saved.model_dump()}


