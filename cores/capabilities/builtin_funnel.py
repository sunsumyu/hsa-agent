"""
cores/capabilities/builtin_funnel.py
====================================
Config-driven 3-Layer Intent Funnel capabilities in the generic base:
  - L1: rule_fast_track (Rule Fast Track — loaded from configs/funnel_capabilities.yaml)
  - L2: small_model_classifier (Keyword/SLM Classifier — loaded from config)
  - L3: llm_fallback (LLM Semantic Fallback — configurable safety net)

Uses a shared Template Method base (``_ConfigDrivenFunnelCapability``) so every
layer loads from YAML, computes a SHA-256 ``config_hash``, and emits
``CapabilityRegistry.modify(...)`` on hot-reload without duplicated boilerplate.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import yaml

from cores.capabilities.registry import CapabilityMetadata, CapabilityPlugin, CapabilityRegistry

_REPO_ROOT = Path(__file__).resolve().parents[2]
_DEFAULT_FUNNEL_CONFIG = _REPO_ROOT / "configs" / "funnel_capabilities.yaml"


def _load_funnel_yaml(config_path: Optional[Path] = None) -> Dict[str, Any]:
    path = config_path or _DEFAULT_FUNNEL_CONFIG
    if not path.exists():
        return {}
    with open(path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def _hash_section(section: Dict[str, Any]) -> str:
    payload = json.dumps(section, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:12]


class _ConfigDrivenFunnelCapability(CapabilityPlugin):
    """Shared Template Method base for YAML-driven funnel capabilities."""

    _section_key: str = ""

    def __init__(self, initial_metadata: CapabilityMetadata, config_path: Optional[Path] = None) -> None:
        self._config_path = config_path
        self.metadata = initial_metadata
        self.reload_from_config(config_path, emit_modify=False)

    def _parse_section(self, raw: Dict[str, Any]) -> None:
        """Override in subclasses to parse layer-specific YAML fields."""

    def reload_from_config(self, config_path: Optional[Path] = None, *, emit_modify: bool = True) -> str:
        raw = _load_funnel_yaml(config_path or self._config_path).get(self._section_key, {})
        self._parse_section(raw)
        new_hash = _hash_section(raw)
        new_ver = str(raw.get("version", self.metadata.version))
        new_prio = int(raw.get("priority", self.metadata.priority))
        old_hash = self.metadata.config_hash
        self.metadata = CapabilityMetadata(
            capability_id=self.metadata.capability_id,
            name=self.metadata.name,
            layer=self.metadata.layer,
            version=new_ver,
            priority=new_prio,
            description=self.metadata.description,
            config_hash=new_hash,
            tags=self.metadata.tags,
        )
        if emit_modify and old_hash != new_hash and CapabilityRegistry.get(self.metadata.capability_id) is not None:
            CapabilityRegistry.modify(
                self.metadata.capability_id,
                version=new_ver,
                config_hash=new_hash,
                reason="funnel config reloaded",
            )
        return new_hash


class RuleFastTrackCapability(_ConfigDrivenFunnelCapability):
    """Layer 1: Config-driven deterministic regex fast track."""

    _section_key = "rule_fast_track"

    def __init__(self, config_path: Optional[Path] = None) -> None:
        self._rules: Tuple[Tuple[re.Pattern[str], str], ...] = ()
        super().__init__(
            CapabilityMetadata(
                capability_id="rule_fast_track",
                name="规则快速通道 (Rule Fast Track)",
                layer="L1_RULE",
                version="1.0.0",
                priority=10,
                description="高频且格式固定的指令直接拦截，零延迟，100%确定性（规则外置 YAML）。",
                config_hash="unloaded",
                tags=("funnel", "zero-cost", "deterministic", "config-driven"),
            ),
            config_path=config_path,
        )

    def _parse_section(self, raw: Dict[str, Any]) -> None:
        compiled: List[Tuple[re.Pattern[str], str]] = []
        for item in raw.get("rules", []):
            pat = item.get("pattern")
            intent = item.get("intent")
            if pat and intent:
                compiled.append((re.compile(pat, re.I), str(intent)))
        self._rules = tuple(compiled)

    async def execute(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        text = str(payload.get("question") or payload.get("input") or "").strip()
        for pattern, intent in self._rules:
            if pattern.search(text):
                return {
                    "handled": True,
                    "intent": intent,
                    "layer": self.metadata.layer,
                    "latency_ms": 1.0,
                    "total_tokens": 0,
                    "cost_usd": 0.0,
                }
        return {"handled": False, "intent": None, "layer": self.metadata.layer, "latency_ms": 1.0, "total_tokens": 0, "cost_usd": 0.0}


class SmallModelClassifierCapability(_ConfigDrivenFunnelCapability):
    """Layer 2: Config-driven lightweight small-model / keyword classifier."""

    _section_key = "small_model_classifier"

    def __init__(self, config_path: Optional[Path] = None) -> None:
        self._intent_keywords: Dict[str, Tuple[str, ...]] = {}
        self._latency_ms: float = 35.0
        self._total_tokens: int = 120
        self._cost_usd: float = 0.0001
        super().__init__(
            CapabilityMetadata(
                capability_id="small_model_classifier",
                name="微调小模型主分类 (Fine-Tuned Small Model)",
                layer="L2_SLM",
                version="1.0.0",
                priority=20,
                description="性价比核心，内化业务知识，极低成本与高确定性（词典外置 YAML）。",
                config_hash="unloaded",
                tags=("funnel", "low-cost", "classifier", "config-driven"),
            ),
            config_path=config_path,
        )

    def _parse_section(self, raw: Dict[str, Any]) -> None:
        kw_map = raw.get("intent_keywords", {})
        self._intent_keywords = {str(k): tuple(str(w).lower() for w in v) for k, v in kw_map.items()}
        self._latency_ms = float(raw.get("latency_ms", 35.0))
        self._total_tokens = int(raw.get("total_tokens", 120))
        self._cost_usd = float(raw.get("cost_usd", 0.0001))

    async def execute(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        text = str(payload.get("question") or payload.get("input") or "").lower()
        for intent, kws in self._intent_keywords.items():
            if any(kw in text for kw in kws):
                return {
                    "handled": True,
                    "intent": intent,
                    "layer": self.metadata.layer,
                    "latency_ms": self._latency_ms,
                    "total_tokens": self._total_tokens,
                    "cost_usd": self._cost_usd,
                }
        return {
            "handled": False,
            "intent": None,
            "layer": self.metadata.layer,
            "latency_ms": self._latency_ms,
            "total_tokens": self._total_tokens,
            "cost_usd": self._cost_usd,
        }


class LLMFallbackCapability(_ConfigDrivenFunnelCapability):
    """Layer 3: Config-driven full LLM semantic reasoning safety net."""

    _section_key = "llm_fallback"

    def __init__(self, config_path: Optional[Path] = None) -> None:
        self._latency_ms: float = 850.0
        self._total_tokens: int = 1800
        self._cost_usd: float = 0.015
        self._default_intent: str = "GENERAL_REASONING"
        super().__init__(
            CapabilityMetadata(
                capability_id="llm_fallback",
                name="大模型语义兜底 (LLM Fallback)",
                layer="L3_LLM",
                version="1.0.0",
                priority=30,
                description="专治长尾低频意图和强上下文推理场景，系统安全网。",
                config_hash="unloaded",
                tags=("funnel", "fallback", "reasoning", "config-driven"),
            ),
            config_path=config_path,
        )

    def _parse_section(self, raw: Dict[str, Any]) -> None:
        self._latency_ms = float(raw.get("latency_ms", 850.0))
        self._total_tokens = int(raw.get("total_tokens", 1800))
        self._cost_usd = float(raw.get("cost_usd", 0.015))
        self._default_intent = str(raw.get("default_intent", "GENERAL_REASONING"))

    async def execute(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        text = str(payload.get("question") or payload.get("input") or "").strip()
        if not text:
            return {"handled": False, "intent": None, "layer": self.metadata.layer, "latency_ms": 0.0, "total_tokens": 0, "cost_usd": 0.0}
        return {
            "handled": True,
            "intent": self._default_intent,
            "layer": self.metadata.layer,
            "latency_ms": self._latency_ms,
            "total_tokens": self._total_tokens,
            "cost_usd": self._cost_usd,
        }


class FunnelPipelineRunner:
    """Executes all currently mounted funnel capabilities ordered by metadata.priority."""

    @classmethod
    async def route(cls, payload: Dict[str, Any]) -> Dict[str, Any]:
        total_latency = 0.0
        total_tokens = 0
        total_cost = 0.0
        for plugin in CapabilityRegistry.list_mounted_plugins(tag="funnel"):
            cid = plugin.metadata.capability_id
            res = await plugin.execute(payload)
            total_latency += float(res.get("latency_ms", 0.0))
            total_tokens += int(res.get("total_tokens", 0))
            total_cost += float(res.get("cost_usd", 0.0))
            if res.get("handled"):
                return {
                    **res,
                    "latency_ms": round(total_latency, 2),
                    "total_tokens": total_tokens,
                    "cost_usd": round(total_cost, 6),
                    "handled_by": cid,
                }
        return {
            "handled": False,
            "intent": None,
            "handled_by": None,
            "latency_ms": round(total_latency, 2),
            "total_tokens": total_tokens,
            "cost_usd": round(total_cost, 6),
        }


def register_builtin_capabilities() -> None:
    """Idempotently register the default 3-layer funnel capabilities."""
    for cls in (RuleFastTrackCapability, SmallModelClassifierCapability, LLMFallbackCapability):
        instance = cls()
        if CapabilityRegistry.get(instance.metadata.capability_id) is None:
            CapabilityRegistry.register(instance, mount=True, reason="builtin funnel init")
