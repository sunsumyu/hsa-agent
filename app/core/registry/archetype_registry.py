"""
app/core/registry/archetype_registry.py
======================================
[V220.0] 领域任务原型注册中心 (Domain Task Archetype Registry)

统一解决 Fowler 代码坏味道 "Shotgun Surgery" (霰弹式修改)：
从当前启用域插件声明的 ``archetypes_path`` YAML 动态加载任务原型（零域启动时为空列表）。

对外提供清晰、高杠杆的深模块接口：
- ArchetypeRegistry.match_archetypes(query: str) -> List[AuditArchetype]
- ArchetypeRegistry.get_primary_archetype(query: str) -> Optional[AuditArchetype]
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import List, Optional, Tuple

import yaml
from loguru import logger


class ArchetypeCategory(str, Enum):
    """医保审计任务原型分类枚举 (用于意图路由与 SQL/规则约束)"""

    RECONCILIATION = "reconciliation"        # 对账核销：跨表/跨口径数量与金额一致性核对（如收费明细 vs 结算清单、账实核对）
    INVENTORY = "inventory"                  # 库存进销存：药品/耗材的入库、出库、盘点结存及进销存倒挂核查
    RANKING = "ranking"                      # 排名统计：按金额、频次等指标聚合排序的 Top-N 分析（通常强依赖 GROUP BY + ORDER BY）
    GENDER_CONFLICT = "gender_conflict"      # 性别冲突：患者性别与诊疗项目/药品/诊断不匹配（如男性开具妇科项目）
    CLINICAL_CATALOG = "clinical_catalog"    # 临床目录：超医保目录、超适应症、超限定支付范围（年龄/科室/级别）等合规校验
    MISSING_COMPANION = "missing_companion"  # 缺失伴随项：主项目存在但缺少必配的前置/伴随项目（如收手术费却无麻醉/检验记录）
    TEMPORAL_OVERLAP = "temporal_overlap"    # 时间重叠：同一主体在时间轴上的冲突（如住院期间门诊刷卡、挂床/重叠住院）
    REVERSAL_REFUND = "reversal_refund"      # 冲正退费：正负抵消记录识别、净额核算及异常退费/冲正行为排查
    SPLIT_BILLING = "split_billing"          # 分解收费：将打包/按次项目拆项计费，或短周期分解住院以规避限额
    DRUG_RESALE = "drug_resale"              # 倒卖药品：跨机构超量开药、超合理用量囤药等疑似“回流药”套保行为
    GENERAL_AUDIT = "general_audit"          # 通用审计：无法归入上述特定原型的复合/通用审计需求（同时作为默认兜底值）


@dataclass(frozen=True)
class AuditArchetype:
    """领域任务原型值对象 (Value Object)"""

    category: ArchetypeCategory
    name: str
    display_name: str
    keywords: Tuple[str, ...]
    target_tables: Tuple[str, ...] = field(default_factory=tuple)
    requires_group_by: bool = False
    forbid_raw_limit: bool = False
    enforcement_hint: Optional[str] = None

    def match_score(self, query: str) -> int:
        """返回匹配度得分 (命中关键词数量)"""
        q = query.lower()
        return sum(1 for kw in self.keywords if kw.lower() in q)


def _load_domain_archetypes(config_path: Optional[Path] = None) -> List[AuditArchetype]:
    resolved = config_path
    if resolved is None:
        from cores.domains.registry import DomainRegistry

        p = DomainRegistry.collect_config_path("archetypes_path")
        resolved = Path(p) if p is not None else None

    if resolved is None or not resolved.exists():
        return []

    try:
        raw = yaml.safe_load(resolved.read_text(encoding="utf-8")) or {}
        items = raw.get("archetypes", []) if isinstance(raw, dict) else []
        loaded: List[AuditArchetype] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            cat_raw = str(item.get("category") or ArchetypeCategory.GENERAL_AUDIT.value)
            try:
                category = ArchetypeCategory(cat_raw)
            except ValueError:
                category = ArchetypeCategory.GENERAL_AUDIT
            loaded.append(
                AuditArchetype(
                    category=category,
                    name=str(item.get("name") or cat_raw),
                    display_name=str(item.get("display_name") or item.get("name") or cat_raw),
                    keywords=tuple(str(k) for k in (item.get("keywords") or ())),
                    target_tables=tuple(str(t) for t in (item.get("target_tables") or ())),
                    requires_group_by=bool(item.get("requires_group_by", False)),
                    forbid_raw_limit=bool(item.get("forbid_raw_limit", False)),
                    enforcement_hint=item.get("enforcement_hint") or None,
                )
            )
        return loaded
    except Exception as exc:
        logger.error(f"[ArchetypeRegistry] Failed to load archetypes from {resolved}: {exc}")
        return []


class ArchetypeRegistry:
    """任务原型注册中心 (Deep Module)"""

    def __init__(self, archetypes: Optional[List[AuditArchetype]] = None, config_path: Optional[Path] = None):
        self._explicit_archetypes = archetypes
        self._config_path = config_path
        self._loaded_archetypes: Optional[List[AuditArchetype]] = list(archetypes) if archetypes is not None else None

    @property
    def _archetypes(self) -> List[AuditArchetype]:
        if self._loaded_archetypes is None:
            self._loaded_archetypes = _load_domain_archetypes(self._config_path)
        return self._loaded_archetypes

    def reload(self) -> None:
        """重新从启用域配置加载任务原型（供域切换或热更新使用）。"""
        if self._explicit_archetypes is not None:
            self._loaded_archetypes = list(self._explicit_archetypes)
        else:
            self._loaded_archetypes = _load_domain_archetypes(self._config_path)

    def get_all(self) -> List[AuditArchetype]:
        return list(self._archetypes)

    def match_archetypes(self, query: str) -> List[AuditArchetype]:
        """根据查询文本返回所有命中的任务原型，按匹配得分降序排序。"""
        if not query:
            return []
        scored = []
        for arch in self._archetypes:
            score = arch.match_score(query)
            if score > 0:
                scored.append((score, arch))
        scored.sort(key=lambda x: x[0], reverse=True)
        return [arch for _, arch in scored]

    def get_primary_archetype(self, query: str) -> Optional[AuditArchetype]:
        """返回最高置信度的主任务原型。"""
        matched = self.match_archetypes(query)
        return matched[0] if matched else None


archetype_registry = ArchetypeRegistry()
