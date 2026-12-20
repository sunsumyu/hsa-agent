"""可选的 Argus ``DomainPlugin`` 适配器（销售与营销 CRM，严格单向依赖，零修改底座）。"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from typing import Any, AsyncGenerator, Dict, List, Optional, Sequence

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def _load(alias: str, filename: str):
    if alias in sys.modules:
        return sys.modules[alias]
    spec = importlib.util.spec_from_file_location(alias, HERE / filename)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[alias] = mod
    spec.loader.exec_module(mod)
    return mod


from app.api.egress.contracts import Audience  # noqa: E402
from cores.domains.registry import DomainEgressSpec, DomainPlugin  # noqa: E402

crm_agent_mod = _load("crm_agent_mod", "crm_agent.py")
crm_api_mod = _load("crm_api_mod", "crm_api.py")


class SalesCRMDomainPlugin(DomainPlugin):
    name = "sales-crm"
    display_name = "销售与营销（CRM）智能体"
    match_priority = 45

    def __init__(self, db_path: Path | str | None = None, *, seed_demo: bool = False) -> None:
        eff_db = Path(db_path) if db_path else HERE / "data" / "sales_crm.db"
        eff_db.parent.mkdir(parents=True, exist_ok=True)
        self.agent = crm_agent_mod.SalesCRMAgent(eff_db)
        if seed_demo:
            self.agent.store.seed_demo_data()

    def get_routers(self) -> Sequence[Any]:
        return (crm_api_mod.build_router(self.agent),)

    def get_model_entries(self) -> List[Dict[str, Any]]:
        return [
            {
                "id": "argus-sales-crm",
                "name": self.display_name,
                "domain": self.name,
                "rule_config_hash": self.agent.rule_engine.config_hash,
            }
        ]

    def get_egress_spec(self) -> DomainEgressSpec:
        return DomainEgressSpec(
            deliverable_nodes=frozenset({"REPORTER"}),
            user_plane_routes=(
                ("GET", "/crm/health"),
                ("GET", "/crm/workbench"),
                ("POST", "/crm/chat"),
                ("POST", "/crm/chat/stream"),
            ),
            ops_plane_routes=(
                ("POST", "/crm/approvals/issue"),
                ("GET", "/crm/quotes"),
                ("GET", "/crm/audit/verify"),
                ("GET", "/crm/rules"),
            ),
            api_namespaces=("/crm/",),
        )

    def bind_checkpointer(self, saver: Any) -> None:
        self.agent.bind_checkpointer(saver)

    def matches_chat_request(self, model_id: Optional[str], message: str) -> bool:
        return bool(model_id and model_id.strip().lower() in ("argus-sales-crm", "sales-crm", "crm"))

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
        for frame in crm_api_mod.iter_crm_sse_frames(res, audience=eff_audience):
            yield frame


def get_plugin(db_path: Path | str | None = None, *, seed_demo: bool = False) -> DomainPlugin:
    return SalesCRMDomainPlugin(db_path=db_path, seed_demo=seed_demo)
