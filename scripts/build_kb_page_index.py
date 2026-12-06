"""为 data/knowledge_base/files/ 下的 PDF 构建「条文号 -> 物理页码」索引 (data/knowledge_base/page_index.json)。

- 有文本层的页直接取文本，扫描页使用 RapidOCR 识别；逐页文本缓存于 page_texts.json，重建索引无需重复 OCR。
- 仅匹配「行首」的条文标题，排除正文中的“依照第X条”交叉引用；
  并按条文序号约束页码单调不减，避免交叉引用/OCR 噪声造成错位。
- 只记录能确定的页码，找不到的条文不写入（运行时不猜页码）。

用法: python scripts/build_kb_page_index.py [--dpi 150] [--reindex-only]
"""
import argparse
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
KB_DIR = ROOT / "data" / "knowledge_base" / "files"
OUT_PATH = ROOT / "data" / "knowledge_base" / "page_index.json"
TEXT_CACHE_PATH = ROOT / "data" / "knowledge_base" / "page_texts.json"
HEADING_RE = re.compile(r"^\s*(第[一二三四五六七八九十百零\d]+条)", re.MULTILINE)

_CN_DIGITS = {"零": 0, "一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}


def article_to_int(article: str):
    """『第二十一条』-> 21；无法解析返回 None。"""
    body = article[1:-1]
    if body.isdigit():
        return int(body)
    total, current = 0, 0
    for ch in body:
        if ch in _CN_DIGITS:
            current = _CN_DIGITS[ch]
        elif ch == "十":
            total += (current or 1) * 10
            current = 0
        elif ch == "百":
            total += (current or 1) * 100
            current = 0
        else:
            return None
    return total + current


def locate_articles(page_texts: list) -> dict:
    """page_texts[i] 为第 i+1 页文本；返回 {条文: 页码}，页码按条文序号单调不减。"""
    candidates = []  # (条文序号, 条文, 页码)，按页、行序
    for pno, text in enumerate(page_texts, 1):
        for art in HEADING_RE.findall(text or ""):
            num = article_to_int(art)
            if num is not None:
                candidates.append((num, art, pno))

    result, floor_page = {}, 1
    best_by_num = {}
    for num, art, pno in candidates:
        if art in result:
            continue
        # 比当前条文序号更小的已定位条文所在最大页，作为页码下限
        floor_page = max((p for n, p in best_by_num.items() if n < num), default=1)
        if pno >= floor_page:
            result[art] = pno
            best_by_num[num] = pno
    return result


def _extract_page_texts(pdf_path: Path, ocr, dpi: int) -> list:
    import fitz

    doc = fitz.open(pdf_path)
    texts = []
    for pno, page in enumerate(doc, 1):
        text = page.get_text() or ""
        if len(text.strip()) < 10:
            pix = page.get_pixmap(dpi=dpi)
            res, _ = ocr(pix.tobytes("png"))
            text = "\n".join(item[1] for item in (res or []))
        texts.append(text)
        print(f"[{pdf_path.name}] page {pno}/{len(doc)} done", flush=True)
    return texts


def build_index(dpi: int, reindex_only: bool) -> dict:
    cache = {}
    if TEXT_CACHE_PATH.is_file():
        cache = json.loads(TEXT_CACHE_PATH.read_text(encoding="utf-8"))

    ocr = None
    index = {}
    for pdf_path in sorted(KB_DIR.glob("*.pdf")):
        texts = cache.get(pdf_path.name)
        if texts is None:
            if reindex_only:
                continue
            if ocr is None:
                from rapidocr_onnxruntime import RapidOCR

                ocr = RapidOCR()
            texts = _extract_page_texts(pdf_path, ocr, dpi)
            cache[pdf_path.name] = texts
            TEXT_CACHE_PATH.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")
        index[pdf_path.name] = {"total_pages": len(texts), "articles": locate_articles(texts)}
        OUT_PATH.write_text(json.dumps(index, ensure_ascii=False, indent=2), encoding="utf-8")
    return index


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--dpi", type=int, default=150)
    parser.add_argument("--reindex-only", action="store_true")
    args = parser.parse_args()
    result = build_index(args.dpi, args.reindex_only)
    for name, entry in result.items():
        print(name, "articles:", len(entry["articles"]))
    print("saved:", OUT_PATH)
