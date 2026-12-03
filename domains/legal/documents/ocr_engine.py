"""
domains/legal/documents/ocr_engine.py
=====================================
离线多模态 OCR 识别深模块 (RapidOCR ONNXRuntime + PyMuPDF 扫描页渲染)：
1. 所有重量级依赖 (rapidocr_onnxruntime / PIL / numpy) 均采用懒加载，保证 CI 精简环境零阻塞；
2. 对纯图像证据 (.png/.jpg/.jpeg/.bmp/.webp) 及纯图片扫描件 PDF 页自动执行本地 OCR；
3. 计算平均识别置信度并在低于 75% 时发出人工复核原件警告。
"""

from __future__ import annotations

import io
from typing import Any, List, Optional, Tuple

from loguru import logger
from pydantic import BaseModel

_LOW_CONFIDENCE_THRESHOLD = 0.75
_ocr_instance: Any = None
_ocr_init_attempted: bool = False


class OCRResult(BaseModel):
    """离线 OCR 识别结构化输出。"""

    text: str
    avg_confidence: float = 0.0
    line_count: int = 0
    engine: str = "rapidocr"
    low_confidence_warning: Optional[str] = None


def _get_rapid_ocr() -> Any:
    """懒加载并缓存 RapidOCR 实例；若环境未安装则返回 None。"""
    global _ocr_instance, _ocr_init_attempted
    if _ocr_init_attempted:
        return _ocr_instance
    _ocr_init_attempted = True
    try:
        from rapidocr_onnxruntime import RapidOCR

        _ocr_instance = RapidOCR()
    except Exception as exc:
        logger.debug(f"[LegalOCR] RapidOCR 不可用或初始化跳过: {exc}")
        _ocr_instance = None
    return _ocr_instance


def extract_text_from_image_bytes(
    image_bytes: bytes,
    *,
    min_confidence: float = 0.5,
) -> OCRResult:
    """从图像字节流中离线识别文本并评估识别置信度。"""
    ocr = _get_rapid_ocr()
    if ocr is None:
        return OCRResult(
            text="",
            avg_confidence=0.0,
            line_count=0,
            engine="unavailable",
            low_confidence_warning="离线 OCR 引擎未安装（rapidocr_onnxruntime），请人工录入或配置 OCR 环境。",
        )

    try:
        import numpy as np
        from PIL import Image

        with Image.open(io.BytesIO(image_bytes)) as img:
            rgb_array = np.array(img.convert("RGB"))
    except Exception as exc:
        raise ValueError(f"图像文件无法解码或格式损坏: {exc}") from exc

    raw_result, _ = ocr(rgb_array)
    if not raw_result:
        return OCRResult(
            text="",
            avg_confidence=0.0,
            line_count=0,
            engine="rapidocr",
            low_confidence_warning="OCR 识别平均置信度低于 75%，建议人工核对原件清晰度。",
        )

    all_pairs: List[Tuple[str, float]] = []
    for item in raw_result:
        if isinstance(item, (list, tuple)) and len(item) >= 3:
            line_txt = str(item[1] or "").strip()
            score = float(item[2] or 0.0)
            if line_txt:
                all_pairs.append((line_txt, score))

    kept = [(t, s) for t, s in all_pairs if s >= min_confidence] or all_pairs
    if not kept:
        return OCRResult(
            text="",
            avg_confidence=0.0,
            line_count=0,
            engine="rapidocr",
            low_confidence_warning="OCR 识别平均置信度低于 75%，建议人工核对原件清晰度。",
        )

    avg_conf = round(sum(s for _, s in kept) / len(kept), 4)
    warning = (
        "OCR 识别平均置信度低于 75%，建议人工核对原件清晰度。"
        if avg_conf < _LOW_CONFIDENCE_THRESHOLD
        else None
    )
    return OCRResult(
        text="\n".join(t for t, _ in kept),
        avg_confidence=avg_conf,
        line_count=len(kept),
        engine="rapidocr",
        low_confidence_warning=warning,
    )


def ocr_scanned_pdf_page(fitz_page: Any, *, dpi: int = 180) -> OCRResult:
    """将纯图像 PDF 页面渲染为 PNG 字节并调用离线 OCR 识别。"""
    pixmap = fitz_page.get_pixmap(dpi=dpi)
    png_bytes = pixmap.tobytes("png")
    return extract_text_from_image_bytes(png_bytes)
