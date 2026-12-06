# -*- coding: utf-8 -*-
"""
app/core/observability/governance.py
====================================
Cohesive observability governance module:
  - ``PIISanitizer``: Recursive PII & credential redaction before telemetry egress
  - ``AdaptiveSampler``: Error/slow/HITL-aware sampling & socket reachability probe
  - ``FeedbackCollector``: HITL auditor acceptance feedback recorder
"""

from __future__ import annotations

import os
import random
import re
import socket
from typing import Any, List, Optional

from loguru import logger

RE_ID_CARD = re.compile(
    r"(?<!\d)([1-9]\d{5})(?:18|19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])(\d{3}[\dXx])(?!\d)"
)
RE_PHONE = re.compile(r"(?<!\d)(1[3-9]\d)\d{4}(\d{4})(?!\d)")
RE_CARD_NO = re.compile(r"(?<!\d)(\d{6})\d{6,12}(\d{4})(?!\d)")
SENSITIVE_KEYS = {"password", "secret", "token", "api_key", "authorization"}
_TOKEN_METRIC_EXACT_KEYS = {"tokens", "token_count", "token_usage"}


def _is_token_metric_key(key_lower: str) -> bool:
    """Allowlist LLM token-usage metric keys so counts are never redacted."""
    return key_lower in _TOKEN_METRIC_EXACT_KEYS or key_lower.endswith("_tokens")


class PIISanitizer:
    """[安全门禁] 医保审计数据合规脱敏器"""

    @classmethod
    def sanitize(cls, val: Any) -> Any:
        """深度递归脱敏 dict, list, tuple, set, str 数据"""
        if isinstance(val, str):
            val = RE_ID_CARD.sub(r"\1**********\2", val)
            val = RE_PHONE.sub(r"\1****\2", val)
            return RE_CARD_NO.sub(r"\1******\2", val)
        if isinstance(val, dict):
            res = {}
            for k, v in val.items():
                k_lower = str(k).lower()
                is_sensitive = (
                    not _is_token_metric_key(k_lower)
                    and any(s in k_lower for s in SENSITIVE_KEYS)
                )
                if is_sensitive and not isinstance(v, (dict, list, tuple, set)):
                    res[k] = "[REDACTED]"
                elif is_sensitive and isinstance(v, (list, tuple, set)):
                    redacted_items = [
                        cls.sanitize(item) if isinstance(item, (dict, list, tuple, set)) else "[REDACTED]"
                        for item in v
                    ]
                    if isinstance(v, tuple):
                        res[k] = tuple(redacted_items)
                    elif isinstance(v, set):
                        res[k] = set(redacted_items)
                    else:
                        res[k] = redacted_items
                else:
                    res[k] = cls.sanitize(v)
            return res
        if isinstance(val, list):
            return [cls.sanitize(item) for item in val]
        if isinstance(val, tuple):
            return tuple(cls.sanitize(item) for item in val)
        if isinstance(val, set):
            return {cls.sanitize(item) for item in val}
        return val


class AdaptiveSampler:
    """[成本控制与可用性保障] 自适应采样与网络熔断器"""

    def __init__(self, sample_rate: float = 0.05, slow_threshold: float = 8.0):
        self.sample_rate = sample_rate
        self.slow_threshold = slow_threshold

    def is_network_reachable(self, host_or_url: str, port: int = 443, timeout: float = 1.0) -> bool:
        """轻量级探测后端链路是否可达；若存在代理环境配置则直接视为可达。"""
        proxy = os.getenv("HTTPS_PROXY") or os.getenv("https_proxy") or os.getenv("ALL_PROXY")
        if proxy:
            return True
        clean_host = (
            host_or_url.replace("https://", "")
            .replace("http://", "")
            .split("/")[0]
            .split(":")[0]
        )
        try:
            with socket.create_connection((clean_host, port), timeout=timeout):
                return True
        except Exception:
            return False

    def should_sample(
        self,
        has_error: bool,
        duration_seconds: float,
        tags: Optional[List[str]] = None,
    ) -> bool:
        """根据异常、慢调用、HITL/Gate 标签及基础采样率判定是否上报追踪记录。"""
        if has_error or duration_seconds >= self.slow_threshold:
            return True
        current_tags = tags or []
        if any("hitl" in t.lower() or "gate" in t.lower() for t in current_tags):
            return True
        return random.random() < self.sample_rate


class FeedbackCollector:
    """[数据飞轮反馈器] 收集现场审计员评价并沉淀至 LangSmith"""

    def __init__(self, client: Optional[Any] = None):
        self._client = client

    def record_auditor_feedback(
        self,
        run_id: str,
        is_accepted: bool,
        feedback_category: Optional[str] = None,
        comment: Optional[str] = None,
    ) -> bool:
        """向 LangSmith 上报人工审计反馈 (HITL Feedback)；异常时安全降级。"""
        if not self._client:
            logger.debug("[FeedbackCollector] LangSmith Client 未激活，静默跳过")
            return False
        try:
            self._client.create_feedback(
                run_id=run_id,
                key="auditor_acceptance",
                score=1.0 if is_accepted else 0.0,
                value=feedback_category,
                comment=comment,
            )
            return True
        except Exception as exc:
            logger.warning(f"⚠️ [FeedbackCollector] 上报反馈异常: {exc}")
            return False
