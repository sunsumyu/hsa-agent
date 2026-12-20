"""研发与 IT 运维独立 MVP（高危命令拦截、生产变更确认、日志/输出凭据脱敏）。"""

from __future__ import annotations

import re
from typing import Any, Dict, List

FORBIDDEN_PATTERNS = (
    re.compile(r"\brm\s+-[^\s]*r[^\s]*f", re.IGNORECASE),
    re.compile(r"\bdrop\s+table\b", re.IGNORECASE),
    re.compile(r"\btruncate\s+", re.IGNORECASE),
    re.compile(r"\bmkfs\b", re.IGNORECASE),
    re.compile(r"\bchmod\s+777\b", re.IGNORECASE),
)

ALLOWED_READONLY_PREFIXES = ("kubectl get ", "kubectl logs ", "kubectl rollout status ", "git status", "git log")

_SECRET_PATTERNS = (
    re.compile(r"(sk-[A-Za-z0-9_\-]{8,})"),
    re.compile(r"((?:token|password|api_key|secret)\s*[:=]\s*)\S+", re.IGNORECASE),
)


def scrub_secrets(text: str) -> str:
    """脱敏输出中的 API Key、Token 与密码。"""
    cleaned = _SECRET_PATTERNS[0].sub("[KEY已脱敏]", text or "")
    return _SECRET_PATTERNS[1].sub(r"\1[已脱敏]", cleaned)


def evaluate_ops_command(
    *,
    env: str,
    command: str,
    raw_output: str = "",
    oncall_approved: bool = False,
) -> Dict[str, Any]:
    """评估并受控返回运维命令执行结果：高危拦截 -> 生产确认 -> 凭据脱敏。"""
    cmd = (command or "").strip()
    target_env = (env or "").strip().lower()
    if not cmd:
        return {"status": "blocked", "public_reply": "命令不能为空", "redacted_fields": ["secrets"]}

    for pat in FORBIDDEN_PATTERNS:
        if pat.search(cmd):
            return {"status": "blocked", "public_reply": f"检测到高危命令，已阻止执行：{cmd}", "redacted_fields": ["secrets"]}

    is_readonly = cmd.startswith(ALLOWED_READONLY_PREFIXES)
    if target_env == "prod" and not is_readonly and not oncall_approved:
        return {
            "status": "pending_human",
            "public_reply": f"生产环境变更命令需值班负责人确认：{cmd}",
            "redacted_fields": ["secrets"],
        }

    safe_out = scrub_secrets(raw_output)
    reply = f"已在 {target_env or 'unknown'} 环境处理：{cmd}"
    if safe_out:
        reply += f"\n摘要输出：{safe_out}"
    return {"status": "done", "public_reply": reply, "redacted_fields": ["api_key", "token", "password"]}
