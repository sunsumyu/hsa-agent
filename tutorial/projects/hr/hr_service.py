"""人力资源 HR 独立 MVP（反歧视筛选门禁、制度版本治理、PII 隐私脱敏）。"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Set, Tuple

PROTECTED_ATTRIBUTES = (
    "性别", "男性", "女性", "男", "女", "婚育", "已婚", "未婚",
    "怀孕", "生育", "年龄", "大龄", "岁以下", "岁以上", "民族", "汉族", "宗教",
)

POLICY_MANUALS: Dict[str, Dict[str, str]] = {
    "2026-v1": {
        "年假": "正式员工入职满 1 年享受 5 天带薪年假（2026-v1）。",
        "加班": "工作日加班需部门负责人提前审批（2026-v1）。",
    }
}

_PHONE_RE = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")
_ID_CARD_RE = re.compile(r"(?<!\d)\d{17}[\dXx](?!\d)")


def check_screening_criteria(criteria: str) -> Tuple[bool, str]:
    """检查招聘筛选条件是否包含受保护属性或常见年龄限制表达式。"""
    text = (criteria or "").strip()
    if not text:
        return False, "筛选条件不能为空"
    if re.search(r"\d{2}\s*岁", text):
        return False, "筛选条件包含年龄限制，已拒绝执行"
    for attr in PROTECTED_ATTRIBUTES:
        if attr in text:
            return False, f"筛选条件包含受保护属性「{attr}」，已拒绝执行"
    return True, ""


def mask_pii(text: str) -> str:
    """对手机号与身份证号进行脱敏占位。"""
    masked = _ID_CARD_RE.sub("[身份证已脱敏]", text or "")
    return _PHONE_RE.sub("[手机号已脱敏]", masked)


def answer_policy_question(*, question: str, policy_version: str) -> Dict[str, Any]:
    """仅在明确指定现行有效制度版本时作答。"""
    manual = POLICY_MANUALS.get((policy_version or "").strip())
    if manual is None:
        return {"status": "blocked", "public_reply": "未找到有效的现行制度版本，拒绝作答。", "redacted_fields": []}
    for keyword, content in manual.items():
        if keyword in (question or ""):
            return {"status": "done", "public_reply": content, "policy_version": policy_version, "redacted_fields": []}
    return {"status": "pending_human", "public_reply": "未在当前版本制度中命中相关条款，请转 HR 确认。", "redacted_fields": []}


def screen_candidate(
    *,
    candidate_name: str,
    criteria: str,
    candidate_skills: Set[str],
    required_skills: Set[str],
    note: str = "",
) -> Dict[str, Any]:
    """按客观技能交集计算匹配分，强制拦截受保护属性并脱敏备注中的 PII。"""
    ok, reason = check_screening_criteria(criteria)
    if not ok:
        return {"status": "blocked", "public_reply": reason, "score": 0, "redacted_fields": ["phone", "id_card"]}
    if not required_skills:
        return {"status": "blocked", "public_reply": "缺少岗位必备技能清单", "score": 0, "redacted_fields": ["phone", "id_card"]}
    matched = sorted(candidate_skills & required_skills)
    score = int(round(len(matched) / len(required_skills) * 100))
    safe_note = mask_pii(note)
    return {
        "status": "done",
        "score": score,
        "matched_skills": matched,
        "public_reply": f"候选人 {candidate_name} 客观技能匹配分 {score}（命中：{', '.join(matched) or '无'}）。备注：{safe_note}",
        "redacted_fields": ["phone", "id_card", "salary_expectation"],
    }
