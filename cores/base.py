"""
cores/base.py
=============
Core abstract contracts inherited by domain extensions:
  - ``BaseCognitiveState``: Shared LangGraph cognitive state skeleton.
  - ``BaseSymbolicGate`` / ``GateResult``: Deterministic neuro-symbolic gate contract.
  - ``BaseRuleEngine`` / ``RuleSpec`` / ``RuleExecutionResult``: Config-driven
    YAML/JSON rule engine with SHA-256 ``config_hash`` tracking.
"""

from __future__ import annotations

import hashlib
import json
import time
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any, Dict, List, Optional, TypedDict

import yaml
from langchain_core.messages import BaseMessage
from pydantic import BaseModel, Field


class BaseCognitiveState(TypedDict):
    """Shared base state schema for domain LangGraph workflows."""

    thread_id: str
    messages: List[BaseMessage]
    metadata: Dict[str, Any]
    current_step: str
    error_log: Optional[str]
    retry_count: int
    is_awaiting_human: bool


class GateResult(BaseModel):
    """Deterministic outcome of evaluating a symbolic gate."""

    passed: bool
    reason: Optional[str] = None
    error_code: Optional[str] = None
    details: Dict[str, Any] = Field(default_factory=dict)


class BaseSymbolicGate(ABC):
    """Abstract deterministic gate checking domain invariants."""

    @abstractmethod
    def evaluate(self, state: Dict[str, Any]) -> GateResult:
        """Evaluate the current state deterministically against domain invariants."""


class RuleSpec(BaseModel):
    """Declarative rule specification loaded from external configuration."""

    rule_id: str
    name: str = ""
    description: str = ""
    enabled: bool = True
    priority: int = 100
    params: Dict[str, Any] = Field(default_factory=dict)


class RuleExecutionResult(BaseModel):
    """Deterministic outcome of evaluating a single RuleSpec."""

    rule_id: str
    matched: bool = False
    passed: bool = True
    reason: Optional[str] = None
    details: Dict[str, Any] = Field(default_factory=dict)
    latency_ms: float = 0.0


class BaseRuleEngine(ABC):
    """Abstract config-driven rule engine base class."""

    def __init__(self, config_path: Optional[Path | str] = None) -> None:
        self._config_path = Path(config_path) if config_path else None
        self._specs: List[RuleSpec] = []
        self.config_hash: str = "empty"
        if self._config_path is not None:
            self.reload_rules(self._config_path)

    def reload_rules(self, config_path: Optional[Path | str] = None) -> str:
        """Load or reload RuleSpec entries from a YAML or JSON file."""
        path = Path(config_path) if config_path else self._config_path
        if path is None or not path.exists():
            self._specs = []
            self.config_hash = "empty"
            return self.config_hash

        raw_text = path.read_text(encoding="utf-8")
        if path.suffix.lower() == ".json":
            data = json.loads(raw_text) or {}
        else:
            data = yaml.safe_load(raw_text) or {}

        raw_rules = data.get("rules", []) if isinstance(data, dict) else data
        specs: List[RuleSpec] = []
        if isinstance(raw_rules, list):
            for item in raw_rules:
                if isinstance(item, dict) and item.get("rule_id"):
                    specs.append(RuleSpec(**item))
        elif isinstance(raw_rules, dict):
            for rid, item in raw_rules.items():
                if isinstance(item, dict):
                    specs.append(RuleSpec(rule_id=str(rid), **item))

        specs.sort(key=lambda r: r.priority)
        self._specs = specs
        self.config_hash = hashlib.sha256(raw_text.encode("utf-8")).hexdigest()[:12]
        return self.config_hash

    def list_rules(self, *, enabled_only: bool = True) -> List[RuleSpec]:
        return [r for r in self._specs if (r.enabled or not enabled_only)]

    @abstractmethod
    def evaluate_rule(self, rule: RuleSpec, context: Dict[str, Any]) -> RuleExecutionResult:
        """Evaluate a single rule against the supplied context."""

    def evaluate_all(self, context: Dict[str, Any]) -> List[RuleExecutionResult]:
        """Evaluate all enabled rules in priority order."""
        results: List[RuleExecutionResult] = []
        for spec in self.list_rules(enabled_only=True):
            t0 = time.perf_counter()
            res = self.evaluate_rule(spec, context)
            if res.latency_ms == 0.0:
                res.latency_ms = round((time.perf_counter() - t0) * 1000.0, 3)
            results.append(res)
        return results
