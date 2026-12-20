"""
domains/legal/plugin.py
=======================
Pluggable DomainPlugin implementation for the Legal Argumentation & Litigation domain.
"""

from __future__ import annotations

from typing import Any, AsyncGenerator, Callable, Dict, List, Optional, Sequence

from cores.domains.registry import DomainEgressSpec, DomainPlugin


_LEGAL_KEYWORDS = (
    "借款", "借条", "欠条", "借钱", "还钱", "本金", "利息", "民间借贷", "买卖合同", "货款",
    "违约金", "起诉", "原告", "被告", "时效", "诉讼时效", "借据", "逾期", "借期", "LPR",
    "转账凭证", "担保", "保证人", "连带责任", "法官", "抗辩", "答辩", "出借人", "借款人",
    "合同法", "民法典", "违约责任", "解除合同", "标的物",
)


class LegalDomainPlugin(DomainPlugin):
    """Legal domain extension plugin."""

    name = "legal"
    display_name = "法律辩法智能体 (Legal Argumentation)"
    match_priority = 200

    def get_routers(self) -> Sequence[Any]:
        from domains.legal.api.routes.legal_chat import router as legal_chat_router
        from domains.legal.api.routes.legal_litigation import router as legal_litigation_router

        return (legal_chat_router, legal_litigation_router)

    def get_model_entries(self) -> List[Dict[str, Any]]:
        return [
            {
                "id": "legal-agent",
                "name": "⚖️ 法律辩法智能体 (三段论与红蓝对抗)",
                "provider": "Argus-Legal",
                "tools_support": True,
                "priority": 999,
                "is_available": True,
                "status_msg": "就绪 (时效刚性计算/4倍LPR/自相矛盾审查)",
            }
        ]

    def get_egress_spec(self) -> DomainEgressSpec:
        from app.api.egress.policy import AnswerProfile

        return DomainEgressSpec(
            answer_profiles={"legal": AnswerProfile()},
            pass_through_prefixes=("/legal",),
            api_namespaces=("/legal",),
        )

    def register_services(self) -> None:
        from app.core.rag.law_metadata_guard import register_abolished_statutes
        from domains.legal.registry.temporal_guard import ABOLISHED_STATUTES

        register_abolished_statutes(ABOLISHED_STATUTES)

    def bind_checkpointer(self, saver: Any) -> None:
        from domains.legal.api.legal_stream_coordinator import legal_stream_coordinator

        legal_stream_coordinator.bind_checkpointer(saver)

    def matches_chat_request(self, model_id: Optional[str], message: str) -> bool:
        if model_id and "audit" in model_id.lower():
            return False
        if model_id and ("legal" in model_id.lower() or "law" in model_id.lower()):
            return True
        if model_id not in (None, "", "auto", "default"):
            return False
        return any(kw in message for kw in _LEGAL_KEYWORDS)

    async def coordinate_stream(
        self,
        *,
        request: Any,
        background_tasks: Any,
        session_id: str,
        model_id: Optional[str],
        message: str,
        stream_format: str = "auto",
        is_sse: bool = False,
        user_id: Optional[str] = None,
        audience: Any = None,
    ) -> AsyncGenerator[str, None]:
        from domains.legal.api.legal_stream_coordinator import legal_stream_coordinator

        async for chunk in legal_stream_coordinator.coordinate_legal_stream(
            session_id=session_id,
            message=message,
            background_tasks=background_tasks,
            is_sse=is_sse,
            user_id=user_id,
            audience=audience,
        ):
            yield chunk

    def get_eval_runners(self) -> Dict[str, Callable[..., Any]]:
        def _build_runner():
            from domains.legal.eval.legal_benchmark import LegalBenchmarkRunner

            return LegalBenchmarkRunner

        return {"legal_benchmark": _build_runner}


def get_plugin() -> DomainPlugin:
    """Factory entrypoint discovered by DomainRegistry."""
    return LegalDomainPlugin()
