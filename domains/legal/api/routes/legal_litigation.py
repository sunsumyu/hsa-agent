"""
app/api/routes/legal_litigation.py
==================================
法律诉讼程序与批量多文件交叉质证补充路由：
- POST /legal/jurisdiction-check : 管辖权与仲裁协议效力确定性门禁校验
- POST /legal/cross-check-files  : 批量上传 PDF/DOCX/图片/文本执行多文档矛盾排查与证据时间轴排序
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional
from urllib.parse import quote

from fastapi import APIRouter, File, Form, HTTPException, Request, Response, UploadFile
from pydantic import BaseModel, Field

from domains.legal.api.routes.legal_chat import _enforce_legal_request_guard, _log_legal_audit
from domains.legal.documents.cross_doc_auditor import CrossDocInput, audit_cross_documents
from domains.legal.documents.dossier_exporter import CaseDossierRequest, build_case_dossier_docx
from domains.legal.gates.guarantee_evaluator import GuaranteeEvaluator
from domains.legal.gates.jurisdiction_evaluator import JurisdictionEvaluator

router = APIRouter(prefix="/legal", tags=["Legal Agent"])


class JurisdictionCheckRequest(BaseModel):
    """管辖权与仲裁条款审查请求体。"""

    cause_of_action: str = Field(default="民间借贷纠纷", description="涉案案由")
    clause_text: str = Field(default="", description="合同管辖或仲裁条款全文")
    claim_amount: Optional[float] = Field(default=None, description="诉讼标的额（元）")
    cross_province: bool = Field(default=False, description="是否存在当事人跨省级行政区划情形")


@router.post("/jurisdiction-check")
async def check_legal_jurisdiction(req: JurisdictionCheckRequest, request: Request):
    """确定性民商事管辖权、专属管辖覆盖与仲裁条款效力判定。"""
    tenant_id, user_id = _enforce_legal_request_guard(request)
    res = JurisdictionEvaluator().evaluate(
        cause_of_action=req.cause_of_action,
        clause_text=req.clause_text,
        claim_amount=req.claim_amount,
        cross_province=req.cross_province,
    )
    _log_legal_audit(
        "JURISDICTION_CHECK",
        tenant_id=tenant_id,
        user_id=user_id,
        cause=req.cause_of_action,
        detail=f"{res.forum}:{res.court_level}",
    )
    return res.model_dump()


@router.post("/cross-check-files")
async def cross_check_legal_uploaded_files(
    request: Request,
    files: List[UploadFile] = File(...),
    cause_of_action: str = Form(default="民间借贷纠纷"),
):
    """批量上传多份真实法律文书/扫描件执行交叉矛盾审计与证据时间轴生成。"""
    tenant_id, user_id = _enforce_legal_request_guard(request)
    if not files or len(files) > 12:
        raise HTTPException(status_code=400, detail="单次批量交叉质证需上传 1 至 12 份文件")

    from app.core.sandbox import SandboxInputRejectedError, SandboxUnavailableError
    from domains.legal.documents.sandbox_upload_bridge import (
        SandboxParseExecutionError,
        extract_uploaded_document_safe,
    )

    inputs: List[CrossDocInput] = []
    file_summaries: List[Dict[str, Any]] = []
    for item in files:
        fname = item.filename or "uploaded.txt"
        raw = await item.read()
        try:
            raw_text, page_count, meta = await extract_uploaded_document_safe(fname, raw)
        except (SandboxInputRejectedError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except SandboxUnavailableError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except SandboxParseExecutionError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        inputs.append(CrossDocInput(filename=fname, content=raw_text))
        file_summaries.append(
            {
                "filename": fname,
                "page_count": page_count,
                "ocr_used": bool(meta.get("ocr_used")),
                "ocr_confidence": meta.get("ocr_confidence"),
                "char_count": len(raw_text),
            }
        )

    res = audit_cross_documents(inputs, cause_of_action=cause_of_action)

    _log_legal_audit(
        "CROSS_CHECK_FILES",
        tenant_id=tenant_id,
        user_id=user_id,
        cause=cause_of_action,
        detail=f"{len(inputs)} files: {res.risk_summary}",
    )
    return {**res.model_dump(), "files": file_summaries}


class GuaranteeCheckRequest(BaseModel):
    """保证方式、保证期间与公司对外担保决议效力审查请求体。"""

    guarantee_clause: str = ""
    principal_due_date: Optional[str] = None
    claim_date: Optional[str] = None
    sued_principal_within_period: bool = False
    demanded_guarantor_within_period: bool = False
    is_corporate_guarantor: bool = False
    is_related_party_guarantee: bool = False
    has_shareholder_resolution: bool = False
    has_board_resolution: bool = False
    is_wholly_owned_subsidiary: bool = False


@router.post("/guarantee-check")
async def check_legal_guarantee(req: GuaranteeCheckRequest, request: Request):
    """确定性审查《民法典》保证责任方式、6个月除斥期间及《公司法》担保决议效力。"""
    tenant_id, user_id = _enforce_legal_request_guard(request)
    res = GuaranteeEvaluator().evaluate(**req.model_dump())
    _log_legal_audit(
        "GUARANTEE_CHECK",
        tenant_id=tenant_id,
        user_id=user_id,
        detail=f"{res.guarantee_mode}:expired={res.guarantee_expired}",
    )
    return res.model_dump()


@router.post("/export-dossier")
async def export_legal_case_dossier(req: CaseDossierRequest, request: Request):
    """汇总管辖、担保、诉讼费测算与跨文档质证时间轴，导出全案工作册 .docx。"""
    tenant_id, user_id = _enforce_legal_request_guard(request)
    docx_bytes, meta = build_case_dossier_docx(req)
    _log_legal_audit(
        "EXPORT_DOSSIER",
        tenant_id=tenant_id,
        user_id=user_id,
        cause=req.cause_of_action,
        detail=f"{meta['forum']}:{meta['conflict_count']} conflicts",
    )
    disp = f"attachment; filename=\"legal_dossier.docx\"; filename*=UTF-8''{quote(meta['filename'])}"
    headers = {
        "Content-Disposition": disp,
        "X-Legal-Forum": str(meta["forum"]),
        "X-Legal-Conflict-Count": str(meta["conflict_count"]),
    }
    return Response(
        content=docx_bytes,
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers=headers,
    )
