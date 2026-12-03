"""
domains/legal/security/pii_guard.py
===================================
可逆个人敏感信息 (PII) 与企业统一社会信用代码脱敏网关。
在将案情文本外发至外部 LLM 前执行可逆占位符替换，并在收到模型响应后无损还原，
确保原始身份证号、银行卡号、手机号、邮箱与统一社会信用代码不离开本地安全边界。
"""

from __future__ import annotations

import re
from typing import Dict, List, Pattern, Tuple

_ID_CARD_18_RE = re.compile(
    r"(?<!\d)[1-9]\d{5}(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{3}[\dXx](?!\d)"
)
_ID_CARD_15_RE = re.compile(r"(?<!\d)[1-9]\d{7}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{3}(?!\d)")
_USCC_RE = re.compile(
    r"(?<![A-Za-z0-9])(?=[0-9A-HJ-NPQRTUWXY]*[A-HJ-NPQRTUWXY])[0-9A-HJ-NPQRTUWXY]{2}\d{6}[0-9A-HJ-NPQRTUWXY]{10}(?![A-Za-z0-9])"
)
_BANK_CARD_RE = re.compile(r"(?<!\d)\d{16,19}(?!\d)")
_MOBILE_RE = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")
_EMAIL_RE = re.compile(r"[A-Za-z0-9_.+-]+@[A-Za-z0-9-]+\.[A-Za-z0-9-.]+")

_PII_RULES: Tuple[Tuple[str, Pattern[str]], ...] = (
    ("ID", _ID_CARD_18_RE),
    ("ID", _ID_CARD_15_RE),
    ("USCC", _USCC_RE),
    ("BANK", _BANK_CARD_RE),
    ("PHONE", _MOBILE_RE),
    ("EMAIL", _EMAIL_RE),
)


class LegalPIIGuard:
    """面向法律文书外发 LLM 的可逆脱敏与还原网关。"""

    def redact(self, text: str) -> Tuple[str, Dict[str, str]]:
        """将文本中的敏感字段替换为可逆占位符，返回 (脱敏后文本, {占位符: 原值})。"""
        if not text:
            return "", {}

        value_to_token: Dict[str, str] = {}
        token_to_value: Dict[str, str] = {}
        counters: Dict[str, int] = {}
        masked = text

        for kind, pattern in _PII_RULES:
            def _repl(match: re.Match[str], _kind: str = kind) -> str:
                raw_val = match.group(0)
                if raw_val in value_to_token:
                    return value_to_token[raw_val]
                idx = counters.get(_kind, 0) + 1
                counters[_kind] = idx
                token = f"[PII_{_kind}_{idx}]"
                value_to_token[raw_val] = token
                token_to_value[token] = raw_val
                return token

            masked = pattern.sub(_repl, masked)

        return masked, token_to_value

    def restore(self, text: str, token_map: Dict[str, str]) -> str:
        """将 LLM 返回文本中的占位符无损还原为原始敏感字段。"""
        if not text or not token_map:
            return text
        restored = text
        for token in sorted(token_map.keys(), key=len, reverse=True):
            restored = restored.replace(token, token_map[token])
        return restored

    def contains_raw_pii(self, text: str) -> bool:
        """检测文本中是否仍残留未脱敏的敏感 PII 字段。"""
        if not text:
            return False
        return any(pattern.search(text) is not None for _, pattern in _PII_RULES)


legal_pii_guard = LegalPIIGuard()
