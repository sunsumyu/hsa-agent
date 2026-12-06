"""
app.core.registry.schema_registry — 数据库 Schema 单一事实源
=====================================================
消灭散弹式硬编码: 表名、字段名、前缀白名单、敏感字段列表
全部从 configs/schema_registry.yaml 加载。

所有模块 (security.py, prompts, audit_rules, tools, agent_graph)
都必须从此处读取 schema 信息, 而非自行硬编码。
"""

from __future__ import annotations

import hashlib
import json
import threading
from pathlib import Path
from typing import Dict, List, Optional, Set

import yaml
from loguru import logger


_REPO_ROOT = next(
    (p for p in Path(__file__).resolve().parents if (p / "configs").is_dir()),
    Path(__file__).resolve().parent.parent.parent.parent,
)
_CONFIG_PATH = _REPO_ROOT / "configs" / "schema_registry.yaml"


class SchemaRegistryEntry:
    """单张表的注册信息。"""

    def __init__(self, data: Dict):
        self.name: str = data["name"]
        self.description: str = data.get("description", "")
        self.alias: str = data.get("alias", self.name)
        self.fields: List[Dict] = data.get("fields", [])
        self.field_names: Set[str] = {f["name"] for f in self.fields}
        self.partition_field: Optional[str] = data.get("partition_field")
        self.default_time_filter: Optional[str] = data.get("default_time_filter")


class SchemaRegistry:
    """
    单一事实源: 所有与数据库结构相关的信息从这里获取。

    用法:
        from app.core.registry.schema_registry import schema_registry

        # 获取主表名
        main_table = schema_registry.get_main_table()

        # 获取所有合法表名前缀
        prefixes = schema_registry.get_valid_prefixes()

        # 获取敏感字段列表 (供脱敏用)
        sensitive = schema_registry.get_sensitive_fields()

        # 获取表的字段列表 (供 prompt 注入)
        fields = schema_registry.get_table_fields("fqz_gz_jzsj_all_ql")
    """

    def __init__(self, config_path: Optional[Path] = None):
        self._explicit_path = config_path
        self._config: Dict = {}
        self._tables: Dict[str, SchemaRegistryEntry] = {}
        self._schema_hash: Optional[str] = None
        self._loaded = False
        # 保护首次加载与 reload 的互斥; 快路径读取不持锁
        self._lock = threading.Lock()

    def _resolve_path(self) -> Optional[Path]:
        if self._explicit_path is not None:
            return self._explicit_path
        from cores.domains.registry import DomainRegistry

        p = DomainRegistry.collect_config_path("schema_registry_path")
        return Path(p) if p is not None else None

    # ── 公共 API ──────────────────────────────────────────────

    def get_main_table(self) -> str:
        """获取主表名（未配置域 Schema 时返回空字符串）。"""
        self._ensure_loaded()
        return self._config.get("main_table", "")

    def get_valid_prefixes(self) -> List[str]:
        """获取合法表名前缀 (供 SQLGuardian 白名单校验)。"""
        self._ensure_loaded()
        return self._config.get("valid_table_prefixes", [])

    def get_sensitive_fields(self) -> Set[str]:
        """获取需脱敏的敏感字段集合。"""
        self._ensure_loaded()
        return set(self._config.get("sensitive_fields", []))

    def get_forbidden_table_names(self) -> Set[str]:
        """获取禁止使用的通用表名 (幻觉表拦截)。"""
        self._ensure_loaded()
        return set(self._config.get("forbidden_table_names", []))

    def get_table(self, table_name: str) -> Optional[SchemaRegistryEntry]:
        """按表名获取注册信息。"""
        self._ensure_loaded()
        return self._tables.get(table_name)

    def get_table_fields(self, table_name: str) -> List[Dict]:
        """获取表的字段列表。"""
        entry = self.get_table(table_name)
        return entry.fields if entry else []

    def get_column_names(self, table_name: str) -> List[str]:
        """[V115.0] 物理兼容层：获取表的物理列名集合"""
        entry = self.get_table(table_name)
        if entry:
            return list(entry.field_names)
        return []

    def get_all_table_names(self) -> List[str]:
        """获取所有已注册的表名。"""
        self._ensure_loaded()
        return list(self._tables.keys())

    def get_schema_hash(self) -> str:
        """返回已加载 Schema 配置的确定性 12 位 SHA-256 指纹。"""
        self._ensure_loaded()
        if self._schema_hash is None:
            if not self._config:
                self._schema_hash = "schema_default"
            else:
                canonical = json.dumps(self._config, sort_keys=True, ensure_ascii=False).encode("utf-8")
                self._schema_hash = hashlib.sha256(canonical).hexdigest()[:12]
        return self._schema_hash

    def get_tables_summary(self) -> str:
        """生成供 Prompt 注入的表摘要文本。"""
        self._ensure_loaded()
        lines = []
        for entry in self._tables.values():
            lines.append(f"- `{entry.name}`: {entry.description}")
        return "\n".join(lines)

    def get_default_time_filter(self, table_name: Optional[str] = None) -> str:
        """获取默认时间过滤条件。"""
        self._ensure_loaded()
        if table_name:
            entry = self._tables.get(table_name)
            if entry and entry.default_time_filter:
                return entry.default_time_filter
        return self._config.get("default_time_filter", "setl_time >= '2024-01-01'")

    def get_db_engine(self) -> str:
        """获取数据库引擎类型 (clickhouse / postgresql 等)。"""
        self._ensure_loaded()
        return self._config.get("db_engine", "clickhouse")

    def get_max_execution_time(self) -> int:
        """获取 SQL 最大执行时间 (秒)。"""
        self._ensure_loaded()
        return self._config.get("max_execution_time", 30)

    def get_max_memory_usage(self) -> str:
        """获取 SQL 最大内存使用量。"""
        self._ensure_loaded()
        return self._config.get("max_memory_usage", "2000000000")

    def get_scene_table_mapping(self) -> List[Dict]:
        """获取场景到数据表的映射列表 (保证自闭环懒加载)。"""
        self._ensure_loaded()
        return self._config.get("scene_table_mapping", [])

    def get_table_relation_graph(self) -> Dict:
        """获取表间关联图谱配置 (保证自闭环懒加载)。"""
        self._ensure_loaded()
        return self._config.get("table_relation_graph", {})

    def get_table_hints(self) -> Dict[str, str]:
        """获取表级选择指引提示模板字典。"""
        self._ensure_loaded()
        return dict(self._config.get("table_hints") or {})

    def get_table_aliases(self) -> Dict[str, str]:
        """获取逻辑表名/中文表名到物理真实表名的映射字典。"""
        self._ensure_loaded()
        return dict(self._config.get("table_aliases") or {})

    def get_column_aliases(self) -> Dict[str, str]:
        """获取逻辑字段/中文列名到物理真实列名的映射字典。"""
        self._ensure_loaded()
        return dict(self._config.get("column_aliases") or {})

    def get_table_columns(self, table_name: str) -> List[str]:
        """获取指定表的所有已知物理字段（融合静态注册表与动态缓存，统一对外深接缝）。"""
        self._ensure_loaded()
        cols = set()
        if entry := self.get_table(table_name):
            cols.update([c.lower() for c in entry.field_names])
        try:
            from app.core.container import ServiceProvider

            schema_manager = ServiceProvider.try_resolve("schema_manager")
            if schema_manager is not None and hasattr(schema_manager, "_schema_cache"):
                for t, dyn_cols in schema_manager._schema_cache.items():
                    if t.lower() == table_name.lower():
                        cols.update([c.lower() for c in dyn_cols])
        except Exception as exc:
            logger.debug(f"[SchemaRegistry] Dynamic schema cache lookup skipped for {table_name}: {exc}")
        return sorted(cols)

    def reload(self) -> None:
        """强制重新加载配置。

        与首次加载共用同一把锁; 先在锁内构建完整新状态再整体替换,
        因此并发读取方要么看到完整旧配置, 要么看到完整新配置,
        不会读到中途被清空的空配置。
        """
        with self._lock:
            self._load_locked()
            self._loaded = True

    # ── 内部逻辑 ──────────────────────────────────────────────

    def _ensure_loaded(self) -> None:
        """惰性加载守卫 (双重检查锁 Double-Checked Locking)。

        快路径无锁读 _loaded, 已加载则零开销返回; 仅在未命中时加锁,
        并在锁内二次检查, 保证并发首次调用只真正执行一次加载。
        """
        if self._loaded:
            return

        with self._lock:
            if self._loaded:
                return
            self._load_locked()
            self._loaded = True

    def _load_locked(self) -> None:
        """实际加载逻辑; 调用方必须持有 self._lock。"""
        resolved_path = self._resolve_path()
        if resolved_path is None or not resolved_path.exists():
            if resolved_path is not None:
                logger.warning(f"[SchemaRegistry] Config not found at {resolved_path}, using defaults.")
            config = self._get_defaults()
        else:
            try:
                with open(resolved_path, "r", encoding="utf-8") as f:
                    config = yaml.safe_load(f) or {}
                logger.info(f"[SchemaRegistry] Loaded config from {resolved_path}")
            except Exception as e:
                logger.error(f"[SchemaRegistry] Failed to load config: {e}")
                config = self._get_defaults()

        # 解析表定义到局部字典, 构建完成后整体替换, 避免读取方看到半成品状态
        tables: Dict[str, SchemaRegistryEntry] = {}
        for table_data in config.get("tables", []):
            entry = SchemaRegistryEntry(table_data)
            tables[entry.name] = entry

        self._config = config
        self._tables = tables
        self._schema_hash = None

    @staticmethod
    def _get_defaults() -> Dict:
        """零域启动时的纯净空默认配置（不含任何特定业务域表名）。"""
        return {
            "db_engine": "clickhouse",
            "main_table": "",
            "valid_table_prefixes": [],
            "sensitive_fields": ["tel", "phone", "mobile", "certno", "addr"],
            "forbidden_table_names": ["users", "orders"],
            "default_time_filter": "",
            "max_execution_time": 30,
            "max_memory_usage": "2000000000",
            "tables": [],
            "table_hints": {},
            "table_aliases": {},
            "column_aliases": {},
        }


# 模块级单例
schema_registry = SchemaRegistry()
