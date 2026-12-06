"""
cores/domains/registry.py
=========================
Pluggable Domain Plugin contract and central registry for discovering, loading,
and dispatching domains.

Each business domain (e.g., ``hsa`` for medical insurance audit, ``legal`` for
legal argumentation & litigation) implements ``DomainPlugin`` and exposes a
``get_plugin() -> DomainPlugin`` factory in ``domains/<name>/plugin.py``.

Controlled by ``ARGUS_ENABLED_DOMAINS`` (comma-separated, default ``"hsa,legal"``).
Setting ``ARGUS_ENABLED_DOMAINS=""`` or ``"none"`` boots the pure generic base
without loading any domain plugins.
"""

from __future__ import annotations

import importlib
import os
import threading
from dataclasses import dataclass, field
from typing import (
    Any,
    AsyncGenerator,
    Callable,
    Dict,
    FrozenSet,
    List,
    Optional,
    Sequence,
    Tuple,
)

from loguru import logger

DEFAULT_ENABLED_DOMAINS = ("hsa", "legal")


@dataclass(frozen=True)
class DomainEgressSpec:
    """Egress policy contributions declared by a domain plugin."""

    answer_profiles: Dict[str, Any] = field(default_factory=dict)
    deliverable_nodes: FrozenSet[str] = frozenset()
    user_plane_routes: Tuple[Tuple[str, str], ...] = ()
    ops_plane_routes: Tuple[Tuple[str, str], ...] = ()
    pass_through_prefixes: Tuple[str, ...] = ()
    api_namespaces: Tuple[str, ...] = ()


class DomainPlugin:
    """Base contract for pluggable domain extensions on top of Argus core."""

    name: str = ""
    display_name: str = ""
    match_priority: int = 100

    def get_routers(self) -> Sequence[Any]:
        """Return FastAPI APIRouter instances contributed by this domain."""
        return ()

    def get_model_entries(self) -> List[Dict[str, Any]]:
        """Return virtual model/agent entries exposed via ``/agent/models``."""
        return []

    def get_egress_spec(self) -> DomainEgressSpec:
        """Return EgressGate policy extensions for this domain."""
        return DomainEgressSpec()

    def register_services(self) -> None:
        """Register domain-specific services into ``ServiceProvider``."""

    def bind_checkpointer(self, saver: Any) -> None:
        """Bind the LangGraph checkpointer to domain stream coordinators."""

    def matches_chat_request(self, model_id: Optional[str], message: str) -> bool:
        """Return True if this domain should handle an incoming ``/agent/chat`` turn."""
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
        """Produce streaming output chunks for a matched chat request."""
        raise NotImplementedError(f"DomainPlugin '{self.name}' does not implement coordinate_stream")
        yield ""  # pragma: no cover

    def get_eval_runners(self) -> Dict[str, Callable[..., Any]]:
        """Return named evaluation runners (e.g. ``{'legal_benchmark': fn}``)."""
        return {}

    def get_prompts_dir(self) -> Optional[Any]:
        """Return optional Path to domain-specific prompt YAML directory."""
        return None

    def get_config_paths(self) -> Dict[str, Any]:
        """Return optional named config paths contributed by this domain."""
        return {}

    def get_persona_prompts(self) -> Dict[str, str]:
        """Return optional domain-specific persona replies for direct turns."""
        return {}


def _parse_enabled_domains(raw: Optional[str]) -> Tuple[str, ...]:
    if raw is None:
        return DEFAULT_ENABLED_DOMAINS
    cleaned = raw.strip()
    if not cleaned or cleaned.lower() in ("none", "off", "false", "0"):
        return ()
    return tuple(part.strip() for part in cleaned.split(",") if part.strip())


class DomainRegistry:
    """Singleton registry managing enabled ``DomainPlugin`` instances."""

    _lock = threading.RLock()
    _plugins: Dict[str, DomainPlugin] = {}
    _loaded: bool = False
    _loaded_spec: Optional[Tuple[str, ...]] = None

    @classmethod
    def reset(cls) -> None:
        """Clear loaded plugins (primarily for tests)."""
        with cls._lock:
            cls._plugins = {}
            cls._loaded = False
            cls._loaded_spec = None

    @classmethod
    def register(cls, plugin: DomainPlugin) -> None:
        """Register a domain plugin instance."""
        if not plugin.name:
            raise ValueError("DomainPlugin.name must be non-empty")
        with cls._lock:
            cls._plugins[plugin.name] = plugin

    @classmethod
    def load_enabled_domains(cls, *, force: bool = False) -> List[DomainPlugin]:
        """Discover and load all domains listed in ``ARGUS_ENABLED_DOMAINS``."""
        enabled = _parse_enabled_domains(os.getenv("ARGUS_ENABLED_DOMAINS"))
        if cls._loaded and not force and cls._loaded_spec == enabled:
            return cls.get_plugins()

        with cls._lock:
            if cls._loaded and not force and cls._loaded_spec == enabled:
                return cls.get_plugins()
            new_plugins: Dict[str, DomainPlugin] = {}
            for domain_name in enabled:
                module_path = f"domains.{domain_name}.plugin"
                try:
                    mod = importlib.import_module(module_path)
                    factory = getattr(mod, "get_plugin", None)
                    if not callable(factory):
                        logger.warning(f"[DomainRegistry] '{module_path}' missing get_plugin(), skipped")
                        continue
                    plugin = factory()
                    if not plugin.name:
                        raise ValueError("DomainPlugin.name must be non-empty")
                    new_plugins[plugin.name] = plugin
                    logger.info(f"[DomainRegistry] Loaded domain plugin: {plugin.name} ({plugin.display_name})")
                except ModuleNotFoundError as exc:
                    logger.warning(f"[DomainRegistry] Domain '{domain_name}' not available ({exc}), skipped")
                except Exception as exc:
                    logger.error(f"[DomainRegistry] Failed to load domain '{domain_name}': {exc}")

            cls._plugins = new_plugins
            cls._loaded = True
            cls._loaded_spec = enabled
        return cls.get_plugins()

    @classmethod
    def get_plugins(cls) -> List[DomainPlugin]:
        """Return loaded plugins sorted by descending ``match_priority``."""
        if not cls._loaded:
            cls.load_enabled_domains()
        with cls._lock:
            plugins = list(cls._plugins.values())
        return sorted(plugins, key=lambda p: p.match_priority, reverse=True)

    @classmethod
    def get_plugin(cls, name: str) -> Optional[DomainPlugin]:
        if not cls._loaded:
            cls.load_enabled_domains()
        with cls._lock:
            return cls._plugins.get(name)

    @classmethod
    def match_chat_plugin(cls, model_id: Optional[str], message: str) -> Optional[DomainPlugin]:
        """Return the highest-priority enabled plugin that claims this chat request."""
        for plugin in cls.get_plugins():
            try:
                if plugin.matches_chat_request(model_id, message):
                    return plugin
            except Exception as exc:
                logger.warning(f"[DomainRegistry] matcher error in '{plugin.name}': {exc}")
        return None

    @classmethod
    def register_all_services(cls) -> None:
        for plugin in cls.get_plugins():
            plugin.register_services()

    @classmethod
    def bind_all_checkpointers(cls, saver: Any) -> None:
        for plugin in cls.get_plugins():
            plugin.bind_checkpointer(saver)

    @classmethod
    def mount_routers(cls, app: Any) -> List[str]:
        mounted: List[str] = []
        for plugin in cls.get_plugins():
            for router in plugin.get_routers():
                app.include_router(router)
                mounted.append(f"{plugin.name}:{getattr(router, 'prefix', '') or '/'}")
        return mounted

    @classmethod
    def collect_model_entries(cls) -> List[Dict[str, Any]]:
        entries: List[Dict[str, Any]] = []
        for plugin in cls.get_plugins():
            entries.extend(plugin.get_model_entries())
        return entries

    @classmethod
    def get_eval_runner(cls, key: str) -> Optional[Callable[..., Any]]:
        for plugin in cls.get_plugins():
            runners = plugin.get_eval_runners()
            if key in runners:
                return runners[key]
        return None

    @classmethod
    def collect_prompts_dirs(cls) -> List[Any]:
        dirs: List[Any] = []
        for plugin in cls.get_plugins():
            p = plugin.get_prompts_dir()
            if p is not None:
                dirs.append(p)
        return dirs

    @classmethod
    def collect_config_path(cls, key: str) -> Optional[Any]:
        for plugin in cls.get_plugins():
            paths = plugin.get_config_paths()
            if key in paths and paths[key] is not None:
                return paths[key]
        return None

    @classmethod
    def collect_persona_prompts(cls) -> Dict[str, str]:
        """Collect persona overrides from the highest-priority enabled domain."""
        for plugin in cls.get_plugins():
            prompts = plugin.get_persona_prompts()
            if prompts:
                return dict(prompts)
        return {}
