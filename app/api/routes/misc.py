"""
app/routes/misc.py
==================
独立小路由集合: models / history / metrics / trace.
从 main.py 提取，保持 API 路径不变。
各端点底层委托至相应深模块 (model_manager, history_manager, usage_tracker)。
"""

from pathlib import Path
from typing import Optional
from urllib.parse import quote

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse
from loguru import logger

from app.api.egress import history_messages_for_client
from app.core.memory.session_store import session_store
from app.infra.model_manager import model_manager
from app.core.memory.history import history_manager
from app.infra.usage_tracker import usage_tracker
from app.api.envelope import ResponseEnvelope

router = APIRouter()


def _history_domain(request: Request, session_id: str) -> Optional[str]:
    """历史所属交付域（决定过滤档位）；会话元数据缺失或标识非法时按最严档位（审计域）处理。"""
    user_id = request.headers.get("X-User-Id") if getattr(request, "headers", None) else None
    try:
        return (session_store.get_session(session_id, user_id=user_id) or {}).get("domain")
    except Exception as exc:
        logger.debug(f"[History] 会话元数据不可读，历史按审计域档位过滤: {exc!r}")
        return None


@router.get("/agent/models")
async def get_models():
    """获取可用模型列表（动态聚合已启用域插件的模型/智能体条目）"""
    from cores.domains.registry import DomainRegistry

    models = model_manager.get_model_list()
    domain_entries = DomainRegistry.collect_model_entries()
    domain_ids = {entry.get("id") for entry in domain_entries if entry.get("id")}
    return domain_entries + [m for m in models if m.get("id") not in domain_ids]


@router.post("/agent/models/probe")
async def probe_models():
    """触发全量算力体检与云端探针自检"""
    await model_manager.probe_all_endpoints()
    return ResponseEnvelope.success(message="全量自检与云端额度同步完成")


@router.get("/agent/history")
async def get_history(request: Request):
    """获取指定会话的历史记录 (禁用自动恢复，确保物理隔离)；只公开用户与 AI 轮次，AI 正文经出口门禁过滤"""
    session_id = request.headers.get("X-Session-Id", "default-python-session")
    history = history_manager.get_history(session_id, auto_recover=False)
    return history_messages_for_client(history, domain=_history_domain(request, session_id))


@router.get("/agent/statistics")
@router.get("/agent/metrics")
async def get_metrics():
    """[V4.8.0] 可视化工具链：返回实时 Token 消耗、模型用量和成本统计"""
    return usage_tracker.get_realtime_metrics()


@router.get("/agent/trajectory")
@router.get("/agent/trace")
async def get_trace():
    """[V4.8.0] 可视化工具链：返回最近一次推演的节点执行轨迹"""
    # 诊断轨迹已迁移至 Phoenix OpenTelemetry
    return ResponseEnvelope.success(
        status="deprecated",
        message="Diagnostic tracing is now handled by Phoenix OpenTelemetry. Please visit the Phoenix UI."
    )


@router.get("/agent/citations/{citation_id}")
async def get_citation_detail(citation_id: str):
    """按 citation_id 查询完整引文溯源记录与原文摘录（供前端点击引用抽屉预览）。"""
    from app.core.rag.citation_store import citation_store

    record = citation_store.get(citation_id)
    if record is None:
        return ResponseEnvelope.error("未找到该引文溯源记录", status_code=404)
    return ResponseEnvelope.success(data=record)


@router.get("/agent/knowledge-base/files/{filename}")
async def get_knowledge_base_file(filename: str):
    """安全预览或下载知识库原始文档（PDF 支持浏览器内联打开并配合 #page=N 定位）。"""
    from app.core.rag.citation_store import get_knowledge_base_files_dir

    clean_name = (filename or "").strip()
    if not clean_name or "/" in clean_name or "\\" in clean_name or ".." in clean_name or Path(clean_name).name != clean_name:
        return ResponseEnvelope.error("非法文件名", status_code=400)

    kb_root = get_knowledge_base_files_dir().resolve()
    target = (kb_root / clean_name).resolve()
    if not target.is_relative_to(kb_root) or not target.is_file():
        return ResponseEnvelope.error("未找到对应的知识库原文件", status_code=404)

    ext = target.suffix.lower()
    media_types = {
        ".pdf": "application/pdf",
        ".html": "text/html; charset=utf-8",
        ".htm": "text/html; charset=utf-8",
        ".doc": "application/msword",
        ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        ".md": "text/markdown; charset=utf-8",
        ".txt": "text/plain; charset=utf-8",
    }
    media_type = media_types.get(ext, "application/octet-stream")
    disposition = "inline" if ext in {".pdf", ".html", ".htm", ".txt", ".md"} else "attachment"
    encoded_name = quote(target.name)
    return FileResponse(
        path=str(target),
        media_type=media_type,
        headers={"Content-Disposition": f"{disposition}; filename*=UTF-8''{encoded_name}"},
    )
