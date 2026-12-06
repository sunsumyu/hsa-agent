"""
app/reporting/conclusion_prompt_builder.py
=========================================
[Matt Pocock Deep Module] 审计结论 LLM Prompt 组装与事实强制对齐深模块

核心职责：
1. 封装针对受限执行与逃生舱的防御性指引 (Fail-Closed 物理异常声明)
2. 封装零检出合规场景的时序防守深度与扫描基数声明
3. 封装正向检出场景的事实强制对齐与金额硬约束
4. 格式化结合全局 CONCLUSION_PROMPT 模板
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional


def _format_citation_ledger_block(retrieved_citations: Optional[List[Dict[str, Any]]]) -> str:
    """将已核验检索台账格式化为 [CITE:<id>] 锚点指引；无台账时明确禁止编造具体条号。"""
    records = [r for r in (retrieved_citations or []) if isinstance(r, dict) and r.get("citation_id")]
    if not records:
        return (
            "6. **【可引用法规限制】**：严禁凭记忆编造未检索到的《法规》条文编号或红头文件文号；"
            "若无已核验条文，直接使用业务合规表述即可，**严禁在正文里输出“未挂载向量库法条台账”等系统状态说明**。\n"
        )
    lines = ["6. **【可引用法规台账（引用下列依据时必须标注对应 `[CITE:<id>]` 锚点）】**："]
    for rec in records[:10]:
        cid = str(rec.get("citation_id") or "").strip()
        title = str(rec.get("law_title") or rec.get("source_doc") or "法规条款").strip()
        article = str(rec.get("article_num") or "").strip()
        snippet = str(rec.get("snippet") or "").replace("\n", " ").strip()[:120]
        lines.append(f"   - [CITE:{cid}] 《{title}》{article} | 摘要: {snippet}")
    return "\n".join(lines) + "\n"


def build_conclusion_prompt(
    user_question: str,
    methodology: str,
    execution_trace: List[str],
    hard_count: int,
    hard_sum: float,
    rewritten_question: Optional[str] = None,
    is_restricted: bool = False,
    retrieved_citations: Optional[List[Dict[str, Any]]] = None,
) -> str:
    """构造事实强制对齐且逻辑白盒化之 LLM 结论生成 Prompt"""

    if is_restricted:
        defense_instruction = (
            "5. **【Fail-Closed 核查未完成声明】（绝对红线）**：当前核查未完成且未取得有效结果，"
            "你必须客观声明本次核查未完成且不代表合规，严禁推断业务合规，严禁向用户暴露内部规则拦截或底层异常细节！\n"
        )
        data_summary = "【执行受限】未能取得有效查询结果集，无法给出违规/合规判定。"
    elif hard_count == 0:
        defense_instruction = (
            "5. **【时序防守深度与数据支撑型声明】**：当前核查物理过滤结果为 0 条。你必须客观陈述物理全量过滤未发现违规记录的事实，并在结论末尾追加关于时序边缘场景的防御性建议。\n"
            "   同时，你必须明确区分“全局扫描基数”与“违规命中数”。格式必须为：“本次核查对底层表进行了全量扫描，在当前严苛的审计特征过滤条件下，最终命中的违规异常明细记录为 0 条。”\n"
        )
        data_summary = f"本次核查对底层表进行了全量扫描，最终命中的违规异常明细记录为 0 条，涉及金额 ¥{hard_sum:,.2f}"
    else:
        defense_instruction = (
            f"5. **事实强制对齐**：当前发现 {hard_count} 条记录，结论必须明确指出违规嫌疑，严禁敷衍。"
            "必须使用纯业务语言表述，严禁出现 SQL 函数（如 COUNT/SUM/trim）、英文数据库字段名、表名或“最小核算单元/主表/向量库”等技术实现术语。\n"
        )
        data_summary = f"共核查出相关违规异常记录 {hard_count} 条，涉及金额 ¥{hard_sum:,.2f}"

    defense_instruction += _format_citation_ledger_block(retrieved_citations)

    from app.core.prompts import CONCLUSION_PROMPT

    prompt_msgs = CONCLUSION_PROMPT.format_messages(
        user_question=rewritten_question or user_question,
        methodology=methodology[:600],
        execution_trace='; '.join(execution_trace[-5:]) if execution_trace else '已完成全路径核查',
        data_summary=data_summary,
        defense_instruction=defense_instruction,
    )
    return "\n\n".join(str(m.content) for m in prompt_msgs if getattr(m, "content", None))
