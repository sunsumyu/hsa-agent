"""
app/api/legal_section_formatters.py
===================================
[Legal Agent] 辩法推演章节格式化器（纯函数）

把图状态节点输出渲染为面向用户的法律文书章节。本模块只决定「章节长什么样」，
不涉及传输格式与可见性；带内暗号帧与放行由出口门禁 (app/api/egress) 负责。
"""

from __future__ import annotations

from typing import Any, Dict, Optional, Tuple


def _get_field(obj: Any, key: str, default: Any = "") -> Any:
    if hasattr(obj, key):
        return getattr(obj, key)
    if isinstance(obj, dict):
        return obj.get(key, default)
    return default


def _format_aligner_section(node_output: Dict[str, Any], cause: str) -> str:
    facts = node_output.get("case_facts", [])
    evidence = node_output.get("evidence_items", [])
    missing = node_output.get("missing_evidence", [])

    facts_lines = [f"- 📌 **要素认定**: {_get_field(f, 'narrative', str(f))}" for f in facts]
    facts_block = "\n".join(facts_lines) if facts_lines else "- 暂无明确客观事实提取"

    ev_lines = [
        f"- 📄 **凭证**: 《{_get_field(e, 'title', str(e))}》（类型: `{_get_field(e, 'evidence_type', '书证')}` | "
        f"状态: `{_get_field(e, 'submission_status', '仅口头陈述提及（待提交）')}` | "
        f"效力: `{_get_field(e, 'authenticity_level', '存疑')}`）"
        for e in evidence
    ]
    ev_block = "\n".join(ev_lines) if ev_lines else "- 尚无已提交的书面/电子证据"

    miss_block = ""
    if missing:
        miss_lines = "\n".join(f"- ❗ {m}" for m in missing)
        miss_block = f"\n\n**【缺失/待补充凭证】**:\n{miss_lines}"

    return (
        f"### 📋 一、涉案案情事实认定与证据审查\n"
        f"> **审判案由**: `{cause}`\n\n"
        f"**【已查明事实要件】**:\n{facts_block}\n\n"
        f"**【证据凭证审查】**:\n{ev_block}{miss_block}\n\n---\n\n"
    )


def _format_planner_section(node_output: Dict[str, Any]) -> str:
    foci_lines = []
    for idx, fc in enumerate(node_output.get("dispute_foci", []), 1):
        stmt = _get_field(fc, "issue_statement", str(fc))
        statutes = _get_field(fc, "governing_statutes", []) or []
        statute_str = ", ".join(statutes) if statutes else "《民法典》相关规定"
        foci_lines.append(f"{idx}. 🎯 **争议焦点 {idx}**: {stmt} *(适用法条: {statute_str})*")
    foci_block = "\n".join(foci_lines) if foci_lines else "- 核心要件基本无争议"
    return f"### 🎯 二、法定构成要件与争议焦点\n{foci_block}\n\n---\n\n"


def _format_dialectic_section(node_output: Dict[str, Any]) -> str:
    turns = node_output.get("dialectic_history", [])
    text = "### ⚔️ 三、法庭红蓝攻防对抗推演\n"
    for turn in turns:
        focus_id = _get_field(turn, "target_focus_id", "")
        p_arg = _get_field(turn, "plaintiff_stance", "")
        d_arg = _get_field(turn, "defendant_defense", "")
        c_strat = _get_field(turn, "counter_strategy", "")
        prefix = f"**[{focus_id}]** " if focus_id else ""
        text += (
            f"{prefix}\n"
            f"- 🔴 **原告攻击要件 (Plaintiff)**: {p_arg}\n"
            f"- 🔵 **被告抗辩防御 (Defendant)**: {d_arg}\n"
            f"- 🛡️ **诉讼突围策略 (Advise)**: {c_strat}\n\n"
        )
    return text + "---\n\n"


def _format_gate_section(node_output: Dict[str, Any]) -> str:
    passed = node_output.get("current_step") == "GATE_PASS"
    error_log = node_output.get("error_log")
    if not passed and error_log:
        return (
            "### 🛡️ 四、神经符号法理门禁审查\n"
            "> [!WARNING]\n"
            "> **法理门禁刚性拦截 / 实体法重大风险**:\n"
            f"> {error_log}\n\n---\n\n"
        )
    return (
        "### 🛡️ 四、神经符号法理门禁审查\n"
        "> [!NOTE]\n"
        "> **神经符号法理门禁审查通过**: 诉讼时效、利息上限与禁止反言审查通过（具体证据原件效力见下述核验提示）。\n\n---\n\n"
    )


def _format_hitl_card(snapshot_values: Dict[str, Any]) -> str:
    missing = list(snapshot_values.get("missing_evidence") or [])
    err = snapshot_values.get("error_log")
    items = []
    if err:
        items.append(f"- 🚨 **硬门禁阻塞项**: {err}")
    for m in missing:
        items.append(f"- 📎 **待补充/核验材料**: {m}")
    if not items:
        items.append("- 📎 **待核验材料**: 当前陈述提及的借条/合同/转账回单尚未提交原件核验")
    items_md = "\n".join(items)
    return (
        "### ⏸️ 人工介入核验：请补充缺失的证据材料\n"
        "> [!IMPORTANT]\n"
        "> 系统检测到关键证据缺口（或证据仅停留在口头陈述、尚未实际提交核验），已**主动中断终审心证**，请补充：\n\n"
        f"{items_md}\n\n"
        "**请直接在下方输入框回复补充证据**（例如：`已补充提交招行银行转账电子回单及借条原件，金额20万元`）；\n"
        "若暂无上述材料，请直接回复 **`跳过`**，系统将基于当前举证状态直接出具法官心证与风险提示。\n\n"
    )


def _render_dialectic_node(node_name: str, node_output: Dict[str, Any], cause: str) -> Optional[Tuple[str, str]]:
    """辩法图节点输出 → (阶段状态文案, 章节正文)。"""
    if node_name == "ALIGNER":
        return "📋 客观事实提取与证据核验完成...", _format_aligner_section(node_output, cause)
    if node_name == "PLANNER":
        return "🎯 已锁定法定构成要件与争议焦点树...", _format_planner_section(node_output)
    if node_name == "DIALECTIC":
        return "⚔️ 红蓝攻防对抗完成，正在执行神经符号门禁...", _format_dialectic_section(node_output)
    if node_name == "GATE":
        return "🛡️ 神经符号门禁刚性审查完毕...", _format_gate_section(node_output)
    if node_name == "REPORTER":
        return "⚖️ 法官终审心证评判与诉讼策略生成完毕", f"{node_output.get('final_disposition', '')}\n\n"
    return None
