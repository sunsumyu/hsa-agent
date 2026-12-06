"""
app/api/stream_circuit_breaker.py
=================================
[Matt Pocock Deep Module] 算力熔断异常分类自愈与降级文案生成器

核心职责：
1. 识别 403 权限配额不足与耗尽（平台分流识别：阿里云百炼 / 火山引擎）
2. 触发黑名单熔断锁定与后台异步健康探针联动
3. 识别 Token 耗尽 (OUT_OF_TOKEN) 结构化协议透传
4. 识别模型标识符不存在等配置缺失异常
5. 输出标准化 Markdown 告警与自愈提示语
"""

from __future__ import annotations

from typing import Any, List, Optional
from loguru import logger


def _format_trace_suffix(run_id: Optional[str]) -> str:
    """将 run_id 格式化为前端可展示的短追踪编号后缀。"""
    if not run_id:
        return ""
    short_id = str(run_id).strip()[:8]
    return f"（追踪编号：`{short_id}`）" if short_id else ""


class StreamCircuitBreaker:
    """流式推演算力熔断与自愈协调器"""

    def _handle_quota_or_pool_failure(
        self,
        err_msg: str,
        resolved_id: Optional[str],
        usage_tracker: Any,
        model_manager: Any,
        background_tasks: Any,
        run_id: Optional[str],
        is_pool_exhausted: bool,
        is_quota_or_balance: bool,
    ) -> None:
        err_lower = err_msg.lower()
        if "not_enough_balance" in err_lower or "not enough balance" in err_lower:
            tag = "BALANCE_EXHAUSTED"
        elif is_pool_exhausted:
            tag = "POOL_EXHAUSTED"
        else:
            tag = "QUOTA_403"

        logger.error(f"🚨 [算力异常:{tag}] run_id={run_id} | model={resolved_id} | detail={err_msg}")
        if is_quota_or_balance and resolved_id:
            is_free_tier = "FreeTierOnly" in err_msg or "free tier" in err_lower
            reason = "FreeTier Limit (Switch Required)" if is_free_tier else "Provider Quota/Balance Exhausted (403)"
            usage_tracker.blacklist_model(resolved_id, reason=reason, permanent=True)
        if background_tasks and hasattr(background_tasks, "add_task"):
            background_tasks.add_task(model_manager.probe_all_endpoints)

    def classify_and_render(
        self,
        err_msg: str,
        resolved_id: Optional[str],
        usage_tracker: Any,
        model_manager: Any,
        background_tasks: Any,
        run_id: Optional[str] = None,
    ) -> List[str]:
        """根据错误类型记录运维根因日志、触发熔断自愈，并返回脱敏后的前端提示文案列表。"""
        trace_suffix = _format_trace_suffix(run_id)
        err_lower = err_msg.lower()

        if "[[[OUT_OF_TOKEN" in err_msg:
            return [f"\n{err_msg}"]

        is_pool_exhausted = (
            any(kw in err_msg for kw in ("算力枯竭", "降级链已全部失效"))
            or "未能成功创建 llm" in err_lower
        )
        is_quota_or_balance = any(
            kw in err_lower
            for kw in (
                "403", "forbidden", "not_enough_balance", "not enough balance",
                "insufficient_quota", "exhausted", "freetieronly", "free tier",
            )
        )
        if is_pool_exhausted or is_quota_or_balance:
            self._handle_quota_or_pool_failure(
                err_msg, resolved_id, usage_tracker, model_manager,
                background_tasks, run_id, is_pool_exhausted, is_quota_or_balance,
            )
            return [f"\n当前智能稽核服务暂时不可用，请稍后重试；如持续异常，请联系系统管理员{trace_suffix}。"]

        if "Model not found" in err_msg:
            logger.error(
                f"🚨 [算力异常:MODEL_CONFIG_MISSING] run_id={run_id} | model={resolved_id} | 请检查 llm_providers.json 配置: {err_msg}"
            )
            return [f"\n当前智能稽核服务配置异常，暂时不可用，请联系系统管理员{trace_suffix}。"]

        logger.error(f"🚨 [核心审计异常] run_id={run_id} | model={resolved_id} | detail={err_msg}")
        return [f"\n当前智能稽核服务暂时不可用，处理已中断，请稍后重试；如持续异常，请联系系统管理员{trace_suffix}。"]


# 全局默认单例
stream_circuit_breaker = StreamCircuitBreaker()
