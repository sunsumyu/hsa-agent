"""
app/core/scene_table_selector.py
=================================
[V2.0 / Matt Pocock Deep Module] 场景感知表选择器与表级指引渲染器。

核心职责：
1. ``SceneMatchEvaluator``：基于信息熵权重、显式表名优先与原型加权的物理表打分
2. ``TableRelationLinker``：主表与关联字典表的自动拓扑拉入
3. ``render_table_guidelines``：从 ``schema_registry`` 读取表专有指引并与原型结构守卫拼接
4. ``SceneTableSelector``：统一对外暴露 ``select_tables`` 与 ``get_enforcement_hint``

注意：全部物理表映射与表指引文案均从当前激活域的 ``schema_registry`` / ``archetype_registry``
动态加载，零域启动时返回空映射（不在通用底座硬编码特定业务表名）。
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from loguru import logger

from app.core.registry.archetype_registry import archetype_registry
from app.core.registry.schema_registry import schema_registry


class SceneMatchEvaluator:
    """场景表匹配打分策略（长词信息熵加权 + 显式表名优先 + 原型增强）"""

    def evaluate(
        self,
        query: str,
        mapping: Dict[str, List[str]],
        reg: Optional[Any] = None,
    ) -> Dict[str, int]:
        """根据查询与场景映射计算各物理表的加权匹配分。"""
        query_lower = query.lower()
        scores: Dict[str, int] = {}

        for table, keywords in mapping.items():
            score = 0
            for kw in keywords:
                if kw.lower() in query_lower:
                    score += len(kw) if len(kw) >= 4 else 1
            if table.lower() in query_lower:
                score += 50
            if score > 0:
                scores[table] = score

        target_reg = reg if reg is not None else archetype_registry
        if target_reg is not None and hasattr(target_reg, "match_archetypes"):
            try:
                for arch in target_reg.match_archetypes(query_lower):
                    for t in getattr(arch, "target_tables", []):
                        scores[t] = scores.get(t, 0) + 2
            except Exception as exc:
                logger.debug(f"[SceneMatchEvaluator] 原型匹配加权跳过: {exc}")

        return scores


scene_match_evaluator = SceneMatchEvaluator()


class TableRelationLinker:
    """表间拓扑关联拉入链接器"""

    def resolve_related_tables(
        self,
        primary_table: str,
        user_query: str,
        relation_graph: Dict[str, Any],
    ) -> List[Tuple[str, str]]:
        """根据主表和用户查询，从关联图谱中解析需要级联拉入的关联字典表列表 [(table, hint)]。"""
        if not relation_graph or primary_table not in relation_graph:
            return []

        graph_entry = relation_graph.get(primary_table, {})
        auto_pull = graph_entry.get("auto_pull", [])
        query_lower = user_query.lower()
        related: List[Tuple[str, str]] = []

        for entry in auto_pull:
            table = entry.get("table", "")
            keywords = entry.get("pull_keywords", [])
            hint = entry.get("hint", "")
            if any(kw.lower() in query_lower for kw in keywords):
                related.append((table, hint))
                logger.info(f"[TableRelationLinker] 关联表命中: {table}")

        return related


table_relation_linker = TableRelationLinker()


def render_table_guidelines(primary_table: str, user_query: str) -> Optional[str]:
    """生成综合物理表选择指引与领域任务原型不变式强约束提示语。"""
    table_hints = schema_registry.get_table_hints()
    table_hint = table_hints.get(primary_table)

    archetype_hints = [
        f"【🚨 {arch.display_name}结构守卫】\n{arch.enforcement_hint}"
        for arch in archetype_registry.match_archetypes(user_query)
        if arch.enforcement_hint
    ]

    if not table_hint and not archetype_hints:
        return None

    parts = []
    if table_hint:
        parts.append(table_hint.strip())
    if archetype_hints:
        parts.append("\n\n".join(archetype_hints))
    return "\n\n".join(parts)


class SceneTableSelector:
    """场景感知的物理表选择器"""

    def __init__(self, evaluator: Optional[SceneMatchEvaluator] = None, linker: Optional[TableRelationLinker] = None):
        self._evaluator = evaluator or scene_match_evaluator
        self._linker = linker or table_relation_linker
        self._mapping = self._load_mapping()
        self._relation_graph = self._load_relation_graph()

    def _load_mapping(self) -> dict:
        """从 schema_registry 与 archetype_registry 动态加载场景映射。"""
        mapping: Dict[str, List[str]] = {}
        try:
            for entry in schema_registry.get_scene_table_mapping():
                table = entry.get("table")
                scenes = entry.get("scenes", [])
                if table and scenes:
                    mapping[table] = list(scenes)
        except Exception as exc:
            logger.warning(f"[SceneTableSelector] 加载场景映射跳过: {exc}")

        try:
            for arch in archetype_registry.get_all():
                for t in arch.target_tables:
                    mapping.setdefault(t, [])
                    for kw in arch.keywords:
                        if kw not in mapping[t]:
                            mapping[t].append(kw)
        except Exception as exc:
            logger.debug(f"[SceneTableSelector] 注入原型关键词跳过: {exc}")

        if mapping:
            logger.info(f"[SceneTableSelector] 加载场景映射: {len(mapping)} 表")
        return mapping

    def _load_relation_graph(self) -> dict:
        """从 schema_registry 加载表间关联图谱。"""
        try:
            graph = schema_registry.get_table_relation_graph()
            if graph:
                logger.info(f"[SceneTableSelector] 加载关联图谱: {len(graph)} 表")
            return graph
        except Exception as exc:
            logger.debug(f"[SceneTableSelector] 关联图谱加载跳过: {exc}")
            return {}

    def get_related_tables(self, primary_table: str, user_query: str) -> List[Tuple[str, str]]:
        """根据主表和用户查询，返回需要拉入的关联表。"""
        return self._linker.resolve_related_tables(
            primary_table=primary_table,
            user_query=user_query,
            relation_graph=self._relation_graph,
        )

    def select_tables(self, user_query: str) -> Tuple[str, List[str]]:
        """根据用户查询选择目标表，返回 (primary_table, all_tables)。"""
        scores = self._evaluator.evaluate(user_query, self._mapping)
        if not scores:
            primary = schema_registry.get_main_table()
            if not primary:
                return "", []
            logger.info(f"[SceneTableSelector] 无场景匹配，使用默认主表: {primary}")
            return primary, [primary]

        primary = max(scores, key=scores.get)
        all_tables = list(scores.keys())

        for table_name, _ in self.get_related_tables(primary, user_query):
            if table_name not in all_tables:
                all_tables.append(table_name)
                logger.info(f"[SceneTableSelector] 关联表拉入: {table_name}")

        logger.info(f"[SceneTableSelector] 场景匹配: 主表={primary}, 表={all_tables}, 分={scores}")
        return primary, all_tables

    def get_enforcement_hint(self, user_query: str) -> Optional[str]:
        """生成综合物理表选择与领域原型强约束提示语。"""
        primary, _ = self.select_tables(user_query)
        if not primary:
            return None
        return render_table_guidelines(primary, user_query)


scene_table_selector = SceneTableSelector()
