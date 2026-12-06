"""
app/reporting/business_column_mapper.py
=======================================
审计物理表名与字段名到中文业务名称的单一事实源映射深模块：
1. 静态精准覆盖 + 动态加载 domains/hsa/configs/schema_registry.yaml 表/字段语义；
2. 基于 sqlglot AST 列血缘反推任意 SQL 投影别名的业务中文列名；
3. 按命名后缀兜底，确保绝不向普通用户裸露英文物理字段名或数据库表名。
"""

from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path
from typing import Dict, Optional, Tuple

from loguru import logger
import sqlglot
from sqlglot import exp
import yaml

_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_PARENS_RE = re.compile(r"\s*[\(（][^\)）]*[\)）]")
_SCHEMA_REGISTRY_PATH = Path(__file__).resolve().parents[1] / "configs" / "schema_registry.yaml"

_COLUMN_LABEL_MAP: Dict[str, str] = {
    "psn_no": "参保人编号",
    "psn_id": "参保人编号",
    "psn_name": "参保人姓名",
    "fixmedins_code": "定点机构编码",
    "fixmedins_name": "医疗机构",
    "hospital": "医疗机构",
    "hosp_name": "医疗机构",
    "org_name": "机构名称",
    "medins_name": "医疗机构",
    "medfee_sumamt": "医疗总费用",
    "hifp_pay": "医保基金支付金额",
    "det_item_fee_sumamt": "明细金额",
    "fee": "涉及金额",
    "amount": "涉及金额",
    "total_amount": "涉及总金额",
    "sum_amt": "累计金额",
    "cnt": "频次/数量",
    "count": "频次/数量",
    "freq": "频次",
    "buy_cnt": "购药次数",
    "total_qty": "累计购药量",
    "daily_qty": "日均购药量",
    "span_days": "跨度天数",
    "psn_drug_pairs": "参保人-药品对数",
    "drug_code": "药品编码",
    "hosp_cnt": "涉及机构数",
    "org_cnt": "涉及机构数",
    "rx_cnt": "购药频次",
    "item_name": "药品/诊疗项目",
    "drug_name": "药品名称",
    "hilist_name": "目录项目名称",
    "disease_code": "诊断编码",
    "diag_code": "诊断编码",
    "diag_name": "主诊断",
    "dise_name": "疾病名称",
    "setl_time": "结算时间",
    "setl_id": "结算单号",
    "mdtrt_id": "就诊编号",
    "gend": "性别",
    "age": "年龄",
    "dept_name": "科室",
    "dr_name": "医师",
}

_TABLE_LABEL_MAP: Dict[str, str] = {
    "fqz_gz_jzsj_all_ql": "医保结算主记录",
    "fqz_fymx_test": "医疗费用明细",
    "fqz_drug_mcs_info_list": "医保药品耗材目录",
}

_FALLBACK_SUFFIX_RULES = (
    (("amt", "fee", "pay", "cost", "price"), "金额指标"),
    (("cnt", "count", "num", "qty"), "数量/频次"),
    (("time", "date"), "时间"),
    (("code", "id", "no"), "编号"),
)


def _clean_field_desc(raw_desc: str) -> str:
    """提炼 schema_registry 字段 desc 中的纯中文业务简称，剥离括号技术注释。"""
    cleaned = _PARENS_RE.sub("", str(raw_desc or "")).strip()
    if "/" in cleaned:
        cleaned = cleaned.split("/", 1)[0].strip()
    return cleaned


@lru_cache(maxsize=1)
def _load_registry_labels() -> Tuple[Dict[str, str], Dict[str, str]]:
    """从 domains/hsa/configs/schema_registry.yaml 懒加载物理表名与字段名的中文语义映射。"""
    col_map: Dict[str, str] = {}
    tbl_map: Dict[str, str] = {}
    if not _SCHEMA_REGISTRY_PATH.exists():
        return col_map, tbl_map
    try:
        data = yaml.safe_load(_SCHEMA_REGISTRY_PATH.read_text(encoding="utf-8")) or {}
        for tbl in data.get("tables") or []:
            if not isinstance(tbl, dict):
                continue
            t_name = str(tbl.get("name") or "").strip().lower()
            t_alias = str(tbl.get("alias") or "").strip()
            if t_name and t_alias:
                tbl_map[t_name] = t_alias
            for fld in tbl.get("fields") or []:
                if not isinstance(fld, dict):
                    continue
                f_name = str(fld.get("name") or "").strip().lower()
                f_desc = _clean_field_desc(str(fld.get("desc") or ""))
                if f_name and f_desc and f_name not in col_map:
                    col_map[f_name] = f_desc
    except Exception as exc:
        logger.debug(f"[BusinessColumnMapper] schema_registry load skipped: {exc}")
    return col_map, tbl_map


def map_column_label(raw_col: str) -> str:
    """将物理列名映射为中文业务列名；优先静态覆盖，其次 schema_registry，再按后缀兜底。"""
    key = (raw_col or "").strip()
    if not key:
        return "业务指标"
    if _CJK_RE.search(key):
        return key

    lower = key.lower()
    if lower in _COLUMN_LABEL_MAP:
        return _COLUMN_LABEL_MAP[lower]

    reg_cols, _ = _load_registry_labels()
    if lower in reg_cols:
        return reg_cols[lower]

    q_match = re.match(r"^p(\d{2})_(.+)$", lower)
    if q_match:
        pct, base_key = q_match.group(1), q_match.group(2)
        base_label = map_column_label(base_key)
        if base_label != "业务指标":
            return f"{base_label}（{pct}分位）"

    for suffixes, label in _FALLBACK_SUFFIX_RULES:
        if any(s in lower for s in suffixes):
            return label
    return "业务指标"


def map_table_label(raw_table: Optional[str]) -> str:
    """将物理表名映射为中文业务数据范围描述，避免对用户暴露数据库表标识。"""
    raw = (raw_table or "").strip()
    if not raw:
        return "医保结算明细库"
    if _CJK_RE.search(raw):
        return raw

    lower = raw.lower()
    if lower in _TABLE_LABEL_MAP:
        return _TABLE_LABEL_MAP[lower]

    _, reg_tables = _load_registry_labels()
    if lower in reg_tables:
        return reg_tables[lower]
    return "医保结算明细库"


def _resolve_agg_suffix(node: exp.Expression) -> str:
    """识别外层投影表达式中的聚合算子中文语义后缀。"""
    if node.find(exp.Sum):
        return "合计"
    cnt_node = node.find(exp.Count)
    if cnt_node is not None:
        return "去重计数" if cnt_node.find(exp.Distinct) else "频次"
    if node.find(exp.Avg):
        return "均值"
    if node.find(exp.Max):
        return "最大值"
    if node.find(exp.Min):
        return "最小值"
    return ""


def infer_sql_column_labels(sql: Optional[str]) -> Dict[str, str]:
    """通过 sqlglot AST 列血缘反推 SQL 输出别名的中文业务列名（Key 为小写别名）。"""
    if not sql or not sql.strip():
        return {}
    try:
        try:
            tree = sqlglot.parse_one(sql, read="clickhouse")
        except Exception:
            tree = sqlglot.parse_one(sql)
    except Exception as exc:
        logger.debug(f"[BusinessColumnMapper] sqlglot parse skipped: {exc}")
        return {}

    select_node = tree if isinstance(tree, exp.Select) else tree.find(exp.Select)
    if select_node is None:
        return {}

    labels: Dict[str, str] = {}
    for proj in select_node.expressions:
        if not isinstance(proj, exp.Alias):
            continue
        alias_name = str(proj.alias or "").strip()
        if not alias_name:
            continue
        alias_key = alias_name.lower()
        if _CJK_RE.search(alias_name):
            labels[alias_key] = alias_name
            continue

        inner = proj.this
        agg_suffix = _resolve_agg_suffix(inner)
        col_node = inner.find(exp.Column)
        if (
            col_node is None
            and (isinstance(inner, exp.Count) or inner.find(exp.Count))
            and alias_key in {"cnt", "count", "total_cnt", "record_count", "row_count"}
        ):
            labels[alias_key] = "记录数"
            continue

        if alias_key in _COLUMN_LABEL_MAP or re.match(r"^p\d{2}_.+$", alias_key):
            direct_label = map_column_label(alias_name)
            if direct_label != "业务指标":
                labels[alias_key] = direct_label
                continue

        if col_node is None:
            labels[alias_key] = "记录数" if isinstance(inner, exp.Count) or inner.find(exp.Count) else map_column_label(alias_name)
            continue

        base_label = map_column_label(col_node.name)
        labels[alias_key] = f"{base_label}（{agg_suffix}）" if agg_suffix else base_label
    return labels
