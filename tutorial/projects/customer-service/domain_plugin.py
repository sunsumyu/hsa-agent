"""可选的 Argus ``DomainPlugin`` 适配器（严格单向依赖，零修改底座代码）。

展示如何将这个完全独立的客服与售后项目按需挂载进 Argus ``DomainRegistry``：
- 仅单向导入 ``cores.domains.registry`` 与 ``app.api.egress``
- 不会污染 ``app/``、``cores/``、``domains/hsa/`` 或 ``domains/legal/``
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, AsyncGenerator, Dict, List, Optional, Sequence

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent.parent.parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from app.api.egress.contracts import Audience  # noqa: E402
from cores.domains.registry import DomainEgressSpec, DomainPlugin  # noqa: E402

from agent import CustomerServiceAgent  # noqa: E402
from api import build_router, iter_egress_sse_frames  # noqa: E402


class CustomerServiceDomainPlugin(DomainPlugin):
    """实现 Argus ``DomainPlugin`` 契约的独立客服与售后插件。"""

    name = "customer-service"
    display_name = "客服与售后智能体"
    match_priority = 50

    def __init__(self, db_path: Path | str | None = None, *, seed_demo: bool = False) -> None:
        eff_db = Path(db_path) if db_path else HERE / "data" / "customer_service.db"
        eff_db.parent.mkdir(parents=True, exist_ok=True)
        self.agent = CustomerServiceAgent(eff_db)
        if seed_demo:
            self.agent.orders.seed_demo_orders()

    def get_routers(self) -> Sequence[Any]:
        return (build_router(self.agent),)

    def get_model_entries(self) -> List[Dict[str, Any]]:
        return [
            {
                "id": "argus-customer-service",
                "name": self.display_name,
                "domain": self.name,
                "rule_config_hash": self.agent.rule_engine.config_hash,
            }
        ]

    def get_egress_spec(self) -> DomainEgressSpec:
        return DomainEgressSpec(
            deliverable_nodes=frozenset({"REPORTER"}),
            user_plane_routes=(
                ("GET", "/cs/health"),
                ("GET", "/cs/workbench"),
                ("POST", "/cs/chat"),
                ("POST", "/cs/chat/stream"),
            ),
            ops_plane_routes=(
                ("POST", "/cs/approvals/issue"),
                ("GET", "/cs/tickets"),
                ("GET", "/cs/audit/verify"),
                ("GET", "/cs/rules"),
            ),
            api_namespaces=("/cs/",),
        )

    def bind_checkpointer(self, saver: Any) -> None:
        self.agent.bind_checkpointer(saver)

    def matches_chat_request(self, model_id: Optional[str], message: str) -> bool:
        if model_id and model_id.strip().lower() in ("argus-customer-service", "customer-service", "cs"):
            return True
        return False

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
        eff_audience = audience if isinstance(audience, Audience) else Audience.END_USER
        res = self.agent.handle_message(
            session_id=session_id,
            user_id=user_id or "anonymous",
            message=message,
        )
        for frame in iter_egress_sse_frames(res, audience=eff_audience):
            yield frame


def get_plugin(db_path: Path | str | None = None, *, seed_demo: bool = False) -> DomainPlugin:
    return CustomerServiceDomainPlugin(db_path=db_path, seed_demo=seed_demo)
