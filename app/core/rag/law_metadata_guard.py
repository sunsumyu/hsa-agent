"""
app/core/rag/law_metadata_guard.py
==================================
法律 RAG 时空版本与部门法元数据守卫：
1. 从 source 提取规范法名与版本日期；
2. 离线构建/加载法规台账（多版本去旧、废止清单标记、部门法归类与效力层级）；
3. 检索前/精排前切点过滤（默认仅现行有效，支持历史日期回溯，空结果安全兜底）；
4. 查询部门法轻路由与软加权精排，降低民事/行政等跨部门法误排。
"""

from __future__ import annotations

import json
import re
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple
from loguru import logger

from app.core.rag.rag_fusion_ranker import (
    _get_item_metadata,
    _item_score,
    _set_item_meta_field,
)

_DATE_RE = re.compile(r"(\d{4})[年\-\./](\d{1,2})(?:[月\-\./](\d{1,2}))?")


def _normalize_date_str(raw: Optional[str]) -> Optional[str]:
    """将常见中文或连字符日期（如 2023年5月、2023-5-1）规范化为 YYYY-MM-DD。"""
    if not raw:
        return None
    m = _DATE_RE.search(str(raw).strip())
    if not m:
        return None
    year = int(m.group(1))
    month = min(max(int(m.group(2)), 1), 12)
    day = min(max(int(m.group(3) or 28), 1), 28)
    return f"{year:04d}-{month:02d}-{day:02d}"


# 默认常见已废止法规兜底清单（法律域插件启动时会通过 register_abolished_statutes 覆写/扩展）
_DEFAULT_ABOLISHED_STATUTES: Tuple[Tuple[str, str, str], ...] = (
    ("《中华人民共和国合同法》", "2021-01-01", "《中华人民共和国民法典》合同编"),
    ("《合同法》", "2021-01-01", "《中华人民共和国民法典》合同编"),
    ("《中华人民共和国侵权责任法》", "2021-01-01", "《中华人民共和国民法典》侵权责任编"),
    ("《侵权责任法》", "2021-01-01", "《中华人民共和国民法典》侵权责任编"),
    ("《中华人民共和国物权法》", "2021-01-01", "《中华人民共和国民法典》物权编"),
    ("《物权法》", "2021-01-01", "《中华人民共和国民法典》物权编"),
    ("《中华人民共和国担保法》", "2021-01-01", "《中华人民共和国民法典》及担保制度司法解释"),
    ("《担保法》", "2021-01-01", "《中华人民共和国民法典》及担保制度司法解释"),
    ("《中华人民共和国婚姻法》", "2021-01-01", "《中华人民共和国民法典》婚姻家庭编"),
    ("《婚姻法》", "2021-01-01", "《中华人民共和国民法典》婚姻家庭编"),
    ("《中华人民共和国民法通则》", "2021-01-01", "《中华人民共和国民法典》总则编"),
    ("《民法通则》", "2021-01-01", "《中华人民共和国民法典》总则编"),
    ("《中华人民共和国民法总则》", "2021-01-01", "《中华人民共和国民法典》总则编"),
    ("《民法总则》", "2021-01-01", "《中华人民共和国民法典》总则编"),
    ("两线三区", "2020-08-20", "2020年修订版民间借贷司法解释（合同成立时一年期LPR四倍上限）"),
    ("24%和36%", "2020-08-20", "2020年修订版民间借贷司法解释（一年期LPR四倍上限）"),
)

_SOURCE_IDENTITY_RE = re.compile(r"^(.+?)_(\d{8})_[0-9a-fA-F]+$")
_FILE_EXT_RE = re.compile(r"\.(?:pdf|md|docx?|txt)$", re.IGNORECASE)

_HIERARCHY_LEVELS: Dict[str, int] = {
    "宪法": 1,
    "法律": 2,
    "司法解释": 3,
    "行政法规": 4,
}

# 顺序敏感：诉讼/程序类与专用劳动法必须在广义行政/民事之前命中
_BRANCH_RULES: Tuple[Tuple[str, Tuple[str, ...]], ...] = (
    ("admin_procedure", ("行政诉讼",)),
    ("criminal", ("刑事诉讼", "刑法", "犯罪", "量刑", "减刑", "假释", "死刑", "拘役", "管制", "治安管理处罚", "监狱法", "看守所", "检察院")),
    ("civil_procedure", ("民事诉讼", "民事执行", "诉讼时效", "审理民事案件", "民商事案件", "执行异议", "执行和解", "执行担保", "仲裁裁决执行", "财产保全", "先予执行", "人民调解", "海事诉讼", "仲裁法")),
    ("labor", ("劳动合同", "劳动法", "劳动争议", "工伤", "社会保险", "职工", "工资", "女职工劳动保护", "安全生产")),
    ("admin", ("行政强制", "行政处罚", "行政许可", "行政复议", "国家赔偿", "公务员", "税收", "税法", "所得税", "增值税", "海关", "环境保护", "食品安全", "药品管理", "传染病防治", "出境入境", "政府采购", "招标投标", "国防", "军事", "人民武装警察")),
    ("finance_econ", ("银行", "证券", "期货", "保险", "票据", "信托", "反垄断", "外汇", "中国人民银行", "金融")),
    ("civil", ("民法典", "合同法", "民间借贷", "欠款", "婚姻", "继承", "物权", "侵权责任", "担保", "租赁", "买卖合同", "建设工程", "房地产", "公司法", "企业破产", "合伙企业", "个人独资", "著作权", "商标", "专利", "反不正当竞争", "商业秘密", "消费者权益")),
)

_DOC_DOMAIN_TO_BRANCH: Dict[str, str] = {
    "民商合同": "civil",
    "劳动社保": "labor",
    "刑事司法": "criminal",
    "行政财税": "admin",
    "保险金融": "finance_econ",
    "数据网安": "admin",
    "医疗医保": "admin",
    "交通建设": "admin",
}

_REPEAL_CATALOG_HINTS = ("予以废止的", "废止部分司法解释", "失效的有关司法解释")

# 2021-01-01 随《民法典》同步废止的代表性旧司法解释（法释〔2020〕16号）
_ABOLISHED_INTERP_HINTS: Tuple[Tuple[str, str], ...] = (
    ("适用《中华人民共和国担保法》若干问题的解释", "《民法典》及担保制度司法解释"),
    ("适用《中华人民共和国婚姻法》若干问题的解释", "《民法典》婚姻家庭编司法解释"),
    ("适用《中华人民共和国合同法》若干问题的解释", "《民法典》合同编通则司法解释"),
    ("适用《中华人民共和国物权法》若干问题的解释", "《民法典》物权编司法解释"),
    ("适用《中华人民共和国继承法》若干问题的意见", "《民法典》继承编司法解释"),
    ("贯彻执行《中华人民共和国民法通则》若干问题的意见", "《民法典》总则编司法解释"),
    ("审理涉及夫妻债务纠纷案件适用法律有关问题的解释", "《民法典》婚姻家庭编司法解释"),
    ("审理离婚案件处理财产分割问题的若干具体意见", "《民法典》婚姻家庭编司法解释"),
)


def _build_abolished_lookup(
    entries: Iterable[Tuple[str, str, str]] = _DEFAULT_ABOLISHED_STATUTES,
) -> Dict[str, Tuple[str, str]]:
    """从废止法清单构建去掉书名号后的映射表。"""
    lookup: Dict[str, Tuple[str, str]] = {}
    for raw_name, abolished_date, replacement in entries:
        clean_name = raw_name.strip("《》")
        if clean_name:
            lookup[clean_name] = (abolished_date, replacement)
    return lookup


_ABOLISHED_LOOKUP: Dict[str, Tuple[str, str]] = _build_abolished_lookup()


def register_abolished_statutes(entries: Iterable[Tuple[str, str, str]]) -> None:
    """供领域插件（如 domains/legal）在启动时注册/更新废止法清单，避免核心层反向导入领域模块。"""
    _ABOLISHED_LOOKUP.update(_build_abolished_lookup(entries))


def _match_abolished_info(canonical_name: str) -> Optional[Tuple[str, str]]:
    """判断规范法名是否命中废止法源清单或废止目录。"""
    if canonical_name in _ABOLISHED_LOOKUP:
        return _ABOLISHED_LOOKUP[canonical_name]
    for k, val in _ABOLISHED_LOOKUP.items():
        if len(k) >= 4 and canonical_name.endswith(k):
            return val
    for hint, replacement in _ABOLISHED_INTERP_HINTS:
        if hint in canonical_name:
            return ("2021-01-01", replacement)
    if any(hint in canonical_name for hint in _REPEAL_CATALOG_HINTS):
        return ("", "已明令废止目录")
    return None


def classify_legal_branch(canonical_name: str, doc_domain: str = "") -> str:
    """按法名关键词优先、doc_domain 兜底确定部门法分类。"""
    name = str(canonical_name or "").strip()
    for branch, keywords in _BRANCH_RULES:
        if any(kw in name for kw in keywords):
            return branch
    mapped = _DOC_DOMAIN_TO_BRANCH.get(str(doc_domain or "").strip())
    return mapped or "general"


def hierarchy_level_from_category(category: str) -> int:
    """映射法规效力层级：宪法(1) > 法律(2) > 司法解释(3) > 行政法规(4) > 其他(5)。"""
    return _HIERARCHY_LEVELS.get(str(category or "").strip(), 5)


def parse_source_identity(source: str) -> Tuple[str, Optional[str]]:
    """从法规 source 提取 `(canonical_name, YYYY-MM-DD)`，兼容目录前缀与文件扩展名。"""
    clean = str(source or "").strip()
    if not clean:
        return "", None
    base = clean.rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
    stem = _FILE_EXT_RE.sub("", base)
    match = _SOURCE_IDENTITY_RE.match(stem)
    if not match:
        return stem, None
    canon, raw_date = match.group(1).strip(), match.group(2)
    try:
        iso_date = datetime.strptime(raw_date, "%Y%m%d").strftime("%Y-%m-%d")
    except ValueError:
        return stem, None
    return canon, iso_date


def _extract_source_record(rec: Any) -> Optional[Dict[str, Any]]:
    if isinstance(rec, str):
        return {"source": rec}
    meta = _get_item_metadata(rec)
    src = str(meta.get("source") or (rec.get("source") if isinstance(rec, dict) else "") or "").strip()
    if not src:
        return None
    date_fallback = str(meta.get("amendment_date") or meta.get("enactment_date") or "").strip() or None
    return {
        "source": src,
        "category": str(meta.get("category") or "").strip(),
        "doc_domain": str(meta.get("doc_domain") or "").strip(),
        "version_date_fallback": date_fallback,
    }


def build_law_registry_meta(records: Iterable[Any]) -> Dict[str, Dict[str, Any]]:
    """基于法规记录构建去旧标废止台账：{source: {canonical_name, version_date, is_active, ...}}。"""
    unique_docs: Dict[str, Dict[str, Any]] = {}
    for rec in records:
        parsed = _extract_source_record(rec)
        if parsed and parsed["source"] not in unique_docs:
            unique_docs[parsed["source"]] = parsed

    grouped: Dict[str, List[Tuple[str, str, Dict[str, Any]]]] = defaultdict(list)
    for src, info in unique_docs.items():
        canon, parsed_date = parse_source_identity(src)
        eff_date = parsed_date or info.get("version_date_fallback") or ""
        grouped[canon].append((eff_date, src, info))

    registry: Dict[str, Dict[str, Any]] = {}
    for canon, versions in grouped.items():
        versions_sorted = sorted(versions, key=lambda x: (x[0], x[1]))
        latest_source = versions_sorted[-1][1]
        abolished = _match_abolished_info(canon)

        for eff_date, src, info in versions_sorted:
            is_latest = src == latest_source
            abolished_date: Optional[str] = None
            superseded_by: Optional[str] = None if is_latest else latest_source
            is_active = is_latest

            if abolished is not None:
                is_active = False
                abolished_date = abolished[0] or None
                superseded_by = abolished[1] if is_latest else latest_source

            registry[src] = {
                "source": src,
                "canonical_name": canon,
                "version_date": eff_date or None,
                "is_active": is_active,
                "abolished_date": abolished_date,
                "superseded_by": superseded_by,
                "legal_branch": classify_legal_branch(canon, info.get("doc_domain", "")),
                "hierarchy_level": hierarchy_level_from_category(info.get("category", "")),
                "category": info.get("category", ""),
            }
    return registry


def load_or_build_law_registry_meta(
    meta_path: str | Path,
    records: Optional[Iterable[Any]] = None,
    *,
    force_rebuild: bool = False,
) -> Dict[str, Dict[str, Any]]:
    """优先读取离线缓存 `law_registry_meta.json`，不存在且提供 `records` 时现场构建并落盘。"""
    path = Path(meta_path)
    if path.exists() and not force_rebuild:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except (OSError, ValueError) as exc:
            logger.debug(f"[LawMetadataGuard] 缓存读取失败将重建: {exc}")

    if records is None:
        return {}
    registry = build_law_registry_meta(records)
    if registry:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(registry, ensure_ascii=False, indent=2), encoding="utf-8")
    return registry


_QUERY_BRANCH_RULES: Tuple[Tuple[str, Tuple[str, ...]], ...] = (
    ("admin_procedure", ("行政诉讼", "民告官")),
    ("admin", ("行政处罚", "行政强制", "行政许可", "行政复议", "国家赔偿", "治安处罚")),
    ("criminal", ("刑事", "犯罪", "量刑", "判刑", "取保候审", "公诉", "有期徒刑", "拘役", "故意伤害")),
    ("labor", ("试用期", "劳动合同", "辞退", "双倍工资", "劳动仲裁", "工伤", "加班费", "经济补偿金")),
    ("civil_procedure", ("民事诉讼", "强制执行", "财产保全", "上诉", "起诉状", "民事判决", "判决书", "管辖权", "诉讼时效")),
    ("civil", ("借钱", "借条", "欠款条", "民间借贷", "房租", "租赁", "买卖合同", "违约金", "离婚", "共同财产", "个人财产", "商业秘密", "侵权", "担保", "保证", "抵押")),
)

# 兼容或冲突矩阵：同族互助（+0.12~+0.15），明显跨部门法扣分
_COMPATIBLE_BRANCHES: Dict[str, Tuple[str, ...]] = {
    "civil_procedure": ("civil_procedure", "civil"),
    "civil": ("civil", "civil_procedure"),
    "labor": ("labor", "civil_procedure"),
    "admin_procedure": ("admin_procedure", "admin"),
    "admin": ("admin", "admin_procedure"),
    "criminal": ("criminal",),
    "finance_econ": ("finance_econ", "civil"),
}

_CONFLICT_BRANCHES: Dict[str, Tuple[str, ...]] = {
    "civil_procedure": ("admin_procedure", "admin", "criminal"),
    "civil": ("admin_procedure", "admin", "criminal"),
    "labor": ("admin_procedure", "admin", "criminal"),
    "admin_procedure": ("criminal", "labor"),
    "admin": ("criminal", "labor"),
    "criminal": ("civil", "civil_procedure", "labor", "admin_procedure"),
}


def infer_query_legal_branch(query: str) -> Optional[str]:
    """轻量确定性识别用户提问的主部门法，无把握时返回 None。"""
    text = str(query or "").strip()
    if not text:
        return None
    # 防“劳动仲裁”与“强制执行”共现或民事包含诉讼字眼时保持顺序优先级
    for branch, keywords in _QUERY_BRANCH_RULES:
        if any(kw in text for kw in keywords):
            return branch
    return None


def _hit_source(hit: Any) -> str:
    meta = _get_item_metadata(hit)
    return str(meta.get("source") or (hit.get("source") if isinstance(hit, dict) else "") or "").strip()


def _is_entry_active_as_of(
    entry: Dict[str, Any],
    canon_latest_as_of: Dict[str, str],
    target_date: Optional[str],
) -> bool:
    if not target_date:
        return bool(entry.get("is_active", True))
    vdate = entry.get("version_date") or ""
    if vdate and vdate > target_date:
        return False
    abolished_date = entry.get("abolished_date")
    if abolished_date and abolished_date <= target_date:
        return False
    canon = entry.get("canonical_name") or ""
    expected_vdate = canon_latest_as_of.get(canon, "")
    if expected_vdate and vdate != expected_vdate:
        return False
    return True


def _source_stem(source: str) -> str:
    clean = str(source or "").strip().replace("\\", "/").rsplit("/", 1)[-1]
    return _FILE_EXT_RE.sub("", clean)


def _lookup_registry_entry(
    registry_meta: Dict[str, Dict[str, Any]],
    src: str,
    by_stem: Dict[str, Dict[str, Any]],
) -> Optional[Dict[str, Any]]:
    return registry_meta.get(src) or by_stem.get(_source_stem(src))


def filter_active_legal_hits(
    hits: List[Any],
    registry_meta: Dict[str, Dict[str, Any]],
    *,
    as_of_date: Optional[str] = None,
    query: Optional[str] = None,
) -> List[Any]:
    """按现行有效或历史时间切点及前置部门法过滤法规切片；若过滤后为空，安全回退原列表。"""
    if not hits or not registry_meta:
        return list(hits)

    by_stem = {_source_stem(k): v for k, v in registry_meta.items() if k}
    norm_date = _normalize_date_str(as_of_date) if as_of_date else None
    canon_latest_as_of: Dict[str, str] = {}
    if norm_date:
        for entry in registry_meta.values():
            canon = entry.get("canonical_name") or ""
            vdate = entry.get("version_date") or ""
            if canon and (not vdate or vdate <= norm_date):
                if vdate >= canon_latest_as_of.get(canon, ""):
                    canon_latest_as_of[canon] = vdate

    filtered: List[Any] = []
    for hit in hits:
        src = _hit_source(hit)
        entry = _lookup_registry_entry(registry_meta, src, by_stem)
        if entry is None or _is_entry_active_as_of(entry, canon_latest_as_of, norm_date):
            filtered.append(hit)

    active_pool = filtered if filtered else list(hits)
    if query:
        q_branch = infer_query_legal_branch(query)
        conflicts = _CONFLICT_BRANCHES.get(q_branch or "", ())
        if conflicts:
            branch_filtered = [
                h for h in active_pool
                if str((_lookup_registry_entry(registry_meta, _hit_source(h), by_stem) or {}).get("legal_branch") or "general") not in conflicts
            ]
            if branch_filtered:
                return branch_filtered
    return active_pool


def _base_ranking_score(hit: Any, fallback_rank_idx: int) -> float:
    meta = _get_item_metadata(hit)
    for key in ("rerank_score", "rrf_score"):
        val = meta.get(key)
        if val is not None:
            try:
                return float(val)
            except (TypeError, ValueError) as exc:
                logger.debug(f"[LawMetadataGuard] 忽略非数值评分字段 {key}: {exc}")
    raw_score = _item_score(hit)
    return raw_score if raw_score > 0.0 else max(0.0, 1.0 - fallback_rank_idx * 0.01)


_PROCEDURAL_NOTICE_RE = re.compile(r"(?:关于调整.*条文序号的决定|关于废止部分.*的决定)")
_CITED_LAW_RE = re.compile(r"《([^》]{2,40})》")


def _strip_statute_prefix(name: str) -> str:
    clean = str(name or "").strip()
    return clean[len("中华人民共和国"):] if clean.startswith("中华人民共和国") else clean


def _hierarchy_and_scope_delta(entry: Dict[str, Any], query: str) -> float:
    """效力层级与窄口径文书加减分：显式《法名》精确命中加分，宪法/法律微升，非海事/非批复场景下的窄口径文书降权。"""
    canon = str(entry.get("canonical_name") or "")
    level = int(entry.get("hierarchy_level") or 5)
    delta = 0.0
    if canon:
        cited = {_strip_statute_prefix(m) for m in _CITED_LAW_RE.findall(query or "")}
        if cited and _strip_statute_prefix(canon) in cited:
            delta += 0.25
    if level in (1, 2):
        delta += 0.05
    if any(tag in canon for tag in ("批复", "复函")) and not any(tag in query for tag in ("批复", "复函")):
        delta -= 0.08
    if "海事" in canon and not any(tag in query for tag in ("海事", "海商", "船舶")):
        delta -= 0.12
    return delta


def apply_legal_branch_rerank_adjustment(
    hits: List[Any],
    query: str,
    registry_meta: Dict[str, Dict[str, Any]],
) -> List[Any]:
    """根据提问部门法与效力层级对精排结果做柔和加减分（同族/母法微升，跨界/窄口径批复及程序性改号决定软惩罚）。"""
    if not hits or not registry_meta:
        return list(hits)

    by_stem = {_source_stem(k): v for k, v in registry_meta.items() if k}
    query_branch = infer_query_legal_branch(query)
    compatible = _COMPATIBLE_BRANCHES.get(query_branch or "", ())
    conflicts = _CONFLICT_BRANCHES.get(query_branch or "", ())

    scored: List[Tuple[float, int, Any]] = []
    for idx, hit in enumerate(hits):
        src = _hit_source(hit)
        entry = _lookup_registry_entry(registry_meta, src, by_stem) or {}
        doc_branch = str(entry.get("legal_branch") or _get_item_metadata(hit).get("legal_branch") or "general")
        base_score = _base_ranking_score(hit, idx)

        delta = _hierarchy_and_scope_delta(entry, query)
        if query_branch:
            if doc_branch == query_branch:
                delta += 0.15
            elif doc_branch in compatible:
                delta += 0.08
            elif doc_branch in conflicts:
                delta -= 0.70

        canon = str(entry.get("canonical_name") or "")
        if _PROCEDURAL_NOTICE_RE.search(src) or (canon and _PROCEDURAL_NOTICE_RE.search(canon)):
            delta -= 0.25

        adjusted = round(base_score + delta, 6)
        _set_item_meta_field(hit, "legal_branch", doc_branch)
        _set_item_meta_field(hit, "branch_adjusted_score", adjusted)
        scored.append((adjusted, -idx, hit))

    scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return [item[2] for item in scored]
