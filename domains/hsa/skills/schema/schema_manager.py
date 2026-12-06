import json
import os
from typing import Any, Dict, List, Optional, Set
from loguru import logger
from domains.hsa.infra.db_conn import get_clickhouse_client


def _clean_bound_value(val: Any) -> str:
    """规范化时间边界值，剥离 ClickHouse 字符串字段尾部制表符与空白。"""
    return str(val or "").replace("\t", "").strip()[:19]


class SchemaManager:
    """
    [V80.0 企业级] 物理 Schema 统一管理器。
    负责从数据库同步真相，并为安全拦截和 Prompt 注入提供唯一权威数据源。
    """
    _app_dir = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    CACHE_PATH = os.path.join(_app_dir, "data", "physical_schema_cache.json")
    
    def __init__(self):
        self._schema_cache: Dict[str, List[str]] = {}
        self._field_metadata: List[Dict] = []
        self._time_bounds: Dict[str, Dict[str, Any]] = {}
        self.load_cache()

    def sync_from_db(self):
        """穿透数据库，抓取最新的字段指纹与分区表物理时间水位线"""
        logger.info("🔄 [SchemaManager] 正在从 ClickHouse 同步物理真相...")
        try:
            client = get_clickhouse_client()
            # 1. 抓取主表及核心表的字段清单 (V128.5 新增 fqz_fymx_test)
            tables = [
                "fqz_gz_jzsj_all_ql",
                "fqz_all_yy_yd",
                "fqz_all_yy_yd_1",
                "fqz_drug_mcs_info_list",
                "fqz_fymx_test",
                "fqz_admdvs",
                "fqz_cgzhan_hosp_fee",
            ]
            new_cache = {}
            new_metadata = []
            new_time_bounds: Dict[str, Dict[str, Any]] = {}
            
            for table in tables:
                try:
                    # [V128.7] 适配 CharsetProxy 的 List[Dict] 标准化输出
                    rows = client.query(f"DESCRIBE TABLE {table}")
                    cols = [row["name"].lower() for row in rows]
                    new_cache[table.upper()] = cols
                    
                    # 构造元数据用于 Prompt 注入
                    for row in rows:
                        new_metadata.append({
                            "field": row["name"].lower(),
                            "type": row["type"],
                            "desc": row.get("comment", row["name"]), # 使用数据库 Comment
                            "table": table
                        })
                    if "setl_time" in cols:
                        try:
                            bounds_rows = client.query(
                                f"SELECT min(setl_time) AS min_t, max(setl_time) AS max_t, count() AS row_count "
                                f"FROM {table} WHERE toString(setl_time) != ''"
                            )
                            if bounds_rows:
                                min_t = _clean_bound_value(bounds_rows[0].get("min_t"))
                                max_t = _clean_bound_value(bounds_rows[0].get("max_t"))
                                row_count = int(bounds_rows[0].get("row_count") or 0)
                                if min_t and max_t:
                                    new_time_bounds[table.upper()] = {
                                        "time_field": "setl_time",
                                        "min_time": min_t,
                                        "max_time": max_t,
                                        "row_count": row_count,
                                    }
                        except Exception as ex_bounds:
                            logger.debug(f"[SchemaManager] 表 {table} 时间水位线探测跳过: {ex_bounds}")
                except Exception as ex_table:
                    logger.warning(f"⚠️ [SchemaManager] 表 {table} 不存在或描述失败，已跳过: {ex_table}")
            
            self._schema_cache = new_cache
            self._field_metadata = new_metadata
            self._time_bounds = new_time_bounds
            self.save_cache()
            logger.success(f"✅ [SchemaManager] 同步完成，共识别 {len(new_metadata)} 个物理字段。")
        except Exception as e:
            logger.warning(f"⚠️ [SchemaManager] ClickHouse 同步跳过/回退至本地缓存: {e}")

    def load_cache(self):
        if os.path.exists(self.CACHE_PATH):
            try:
                with open(self.CACHE_PATH, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    self._schema_cache = data.get("cache", {})
                    self._field_metadata = data.get("metadata", [])
                    self._time_bounds = data.get("time_bounds", {})
            except Exception:
                self.sync_from_db()
        else:
            self.sync_from_db()

    def save_cache(self):
        os.makedirs(os.path.dirname(self.CACHE_PATH), exist_ok=True)
        with open(self.CACHE_PATH, "w", encoding="utf-8") as f:
            json.dump({
                "cache": self._schema_cache,
                "metadata": self._field_metadata,
                "time_bounds": self._time_bounds,
            }, f, ensure_ascii=False, indent=2)

    def get_all_columns(self) -> Set[str]:
        """获取全量物理字段白名单"""
        all_cols = set()
        for cols in self._schema_cache.values():
            all_cols.update(cols)
        return all_cols

    def get_metadata(self) -> List[Dict]:
        return self._field_metadata

    def get_table_time_bounds(self, table_name: str) -> Optional[Dict[str, Any]]:
        """获取指定物理表的实际时间跨度与基准上限（若未同步则回退 None）。"""
        if not table_name:
            return None
        bounds = self._time_bounds.get(table_name.upper())
        return dict(bounds) if isinstance(bounds, dict) else None

    def get_all_time_bounds(self) -> Dict[str, Dict[str, Any]]:
        """返回所有已同步表的物理时间跨度映射。"""
        return {k: dict(v) for k, v in self._time_bounds.items() if isinstance(v, dict)}

# Backward-compatible alias, delegates to DI container
from app.core.container import LazyProxy

schema_manager = LazyProxy("schema_manager")
