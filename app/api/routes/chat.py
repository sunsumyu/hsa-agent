"""
app/routes/chat.py
==================
核心流式对话与反馈路由，薄控制器 (Thin Controller) 设计。
保持 API 路径不变: /agent/chat, /agent/feedback
遵循 Matt Pocock 设计哲学：
- 控制器极薄 (Thin Controller)：无复杂业务逻辑，纯做 DTO 校验与分发
- 核心流式循环委托至 ChatStreamCoordinator 深模块
- 反馈收集全权委托至 ObservabilityService 深模块
"""

from typing import Any, Dict, Optional
from pydantic import BaseModel, Field
from fastapi import APIRouter, BackgroundTasks, HTTPException, Request
from fastapi.responses import StreamingResponse
from loguru import logger

from app.api.chat_stream import extract_chat_effort_level, parse_chat_request
from app.api.chat_stream_coordinator import chat_stream_coordinator
from app.core.context.context import effort_level_context
from app.core.container import ServiceProvider

router = APIRouter()


class FeedbackDTO(BaseModel):
    """人工审计反馈数据传输对象"""
    run_id: str = Field(..., description="LangSmith Run ID")
    score: float = Field(..., ge=0.0, le=1.0, description="评分：1.0 满意/通过，0.0 纠错/差评")
    category: Optional[str] = Field(None, description="错误分类，如 SQL_ERROR, WRONG_AMOUNT, HALLUCINATION")
    comment: Optional[str] = Field(None, description="人工批注或校准答案")


def _attach_sse_replay(
    request: Request,
    stream_gen: Any,
    session_id: str,
    resp_headers: Dict[str, str],
    domain: str = "generic",
) -> Any:
    from app.api.stream_replay_buffer import stream_replay_buffer

    req_user_id = request.headers.get("X-User-Id")
    req_tenant_id = request.headers.get("X-Tenant-Id")
    handle = stream_replay_buffer.start_stream(
        stream_gen,
        session_id=session_id,
        tenant_id=req_tenant_id,
        user_id=req_user_id,
        domain=domain,
    )
    resp_headers["X-Stream-Id"] = handle.stream_id
    return stream_replay_buffer.subscribe(
        handle.stream_id,
        tenant_id=req_tenant_id,
        user_id=req_user_id,
    )


async def _bind_effort_stream(stream_gen: Any, effort_level: Optional[str]):
    if not effort_level:
        async for chunk in stream_gen:
            yield chunk
        return
    token = effort_level_context.set(effort_level)
    try:
        async for chunk in stream_gen:
            yield chunk
    finally:
        effort_level_context.reset(token)


@router.post("/agent/chat")
async def chat(request: Request, background_tasks: BackgroundTasks):
    """
    流式对话接口。强化了企业级安全过滤器：
    1. 彻底拦截所有 <thought> 标签变体。
    2. 对物理表名进行脱敏。
    3. 支持会话自动寻回与中继恢复。
    """
    message, model_id, session_id = await parse_chat_request(request)
    try:
        effort_level = await extract_chat_effort_level(request)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    logger.info(
        f"收到请求 [Session: {session_id}][Model: {model_id}][Effort: {effort_level or 'default'}]: {message}"
    )

    # [Matt Deep Module] 双轨内容协商 (Content Negotiation): 自动协商标准 SSE 与历史带内暗号
    accept_hdr = request.headers.get("accept", "")
    query_fmt = request.query_params.get("format", "")
    is_sse = ("text/event-stream" in accept_hdr) or (query_fmt == "sse")
    stream_format = "sse" if is_sse else "legacy"

    stream_gen = _bind_effort_stream(
        chat_stream_coordinator.coordinate_stream(
            request=request,
            background_tasks=background_tasks,
            session_id=session_id,
            model_id=model_id,
            message=message,
            stream_format=stream_format,
        ),
        effort_level,
    )

    resp_headers = {
        "Cache-Control": "no-cache, no-store, must-revalidate",
        "Pragma": "no-cache",
        "Expires": "0",
        "X-Stream-Protocol": "typed-sse-v2" if is_sse else "legacy-inband-v1",
        "X-Session-Id": session_id,
    }
    if effort_level:
        resp_headers["X-Effort-Level"] = effort_level
    if is_sse:
        from cores.domains.registry import DomainRegistry

        matched = DomainRegistry.match_chat_plugin(model_id, message)
        token = effort_level_context.set(effort_level) if effort_level else None
        try:
            stream_gen = _attach_sse_replay(
                request,
                stream_gen,
                session_id,
                resp_headers,
                domain=matched.name if matched else "generic",
            )
        finally:
            if token is not None:
                effort_level_context.reset(token)

    media_type = "text/event-stream" if is_sse else "text/plain"

    return StreamingResponse(
        stream_gen,
        media_type=media_type,
        headers=resp_headers,
    )


@router.post("/agent/feedback")
async def submit_feedback(dto: FeedbackDTO):
    """
    [薄控制器] 接收人工审计点赞/纠错反馈并回流至数据飞轮
    """
    logger.info(f"收到人工审计反馈 [RunID: {dto.run_id}][Score: {dto.score}]: {dto.category or 'N/A'}")
    obs = ServiceProvider.resolve("observability")
    success = obs.record_feedback(
        run_id=dto.run_id,
        score=dto.score,
        category=dto.category,
        comment=dto.comment,
    )
    if dto.score < 0.5:
        from app.core.evaluation.badcase_collector import badcase_collector

        badcase_collector.record(
            "USER_THUMBS_DOWN",
            dto.comment or f"negative_feedback:{dto.run_id}",
            trace_id=dto.run_id,
            detail=dto.category or "",
            metadata={"score": dto.score},
        )
    return {"success": success, "run_id": dto.run_id}
