"""
Model Pool Router Deep Module.
Adheres to Matt Pocock's Deep Module design: encapsulates pool endpoint selection,
adaptive fallback chains (with_fallbacks), and role-based asynchronous routing.
"""
import time
from typing import Optional, Dict, Any, Tuple
from loguru import logger


class ModelPoolRouter:
    """算力池智能寻址与角色路由深模块。

    封装三大核心路由能力：
    1. 池内选优与自动降级链（`get_llm_from_pool`）：按权重/稳定性/余量选出主端点，
       并将同池内其他未限流端点通过 LangChain `.with_fallbacks()` 串联为容灾链；
    2. 按需自适应路由（`get_adaptive_llm`）：支持指定模型直连或按是否需要工具调用自动分池；
    3. 角色绑定与冷却躲避（`get_llm_by_role`）：支持配置覆盖、角色优先端点绑定及冷却节点递归换绑。
    """

    def __init__(self, pool_manager: Any = None, usage_tracker: Any = None, llm_factory: Any = None):
        """支持按需延迟加载或外部注入池管理器、用量追踪器与模型工厂。"""
        self._pool_manager = pool_manager
        self._usage_tracker = usage_tracker
        self._llm_factory = llm_factory

    @property
    def pool_manager(self):
        """延迟获取全局 `endpoint_pool_manager` 单例。"""
        if self._pool_manager is None:
            from app.infra.endpoint_pool_manager import endpoint_pool_manager
            self._pool_manager = endpoint_pool_manager
        return self._pool_manager

    @property
    def usage_tracker(self):
        """延迟获取全局 `usage_tracker` 单例。"""
        if self._usage_tracker is None:
            from app.infra.usage_tracker import usage_tracker
            self._usage_tracker = usage_tracker
        return self._usage_tracker

    @property
    def llm_factory(self):
        """延迟构造 `LLMFactory` 实例。"""
        if self._llm_factory is None:
            from app.infra.llm_factory import LLMFactory
            self._llm_factory = LLMFactory()
        return self._llm_factory

    @staticmethod
    def _current_principal_role() -> Optional[str]:
        try:
            from app.core.context.context import principal_context
            principal = principal_context.get()
            return getattr(principal, "role", None) if principal else None
        except Exception as exc:
            logger.debug(f"[PoolRouter] Could not read principal_context: {exc}")
            return None

    @staticmethod
    def _resolve_rule(
        role: Optional[str],
        complexity: str = "MEDIUM",
        effort_level: Optional[str] = None,
    ) -> Any:
        try:
            from app.infra.routing_policy import get_routing_policy
            return get_routing_policy().resolve_rule(
                role or "*",
                complexity=complexity,
                effort_level=effort_level,
            )
        except Exception as exc:
            logger.debug(f"[PoolRouter] Routing policy resolution skipped: {exc}")
            return None

    @staticmethod
    def _resolve_effort_preset(effort_level: Optional[str]) -> Any:
        try:
            from app.infra.routing_policy import get_routing_policy
            return get_routing_policy().resolve_effort_level(effort_level)
        except Exception as exc:
            logger.debug(f"[PoolRouter] Effort preset resolution skipped: {exc}")
            return None

    @staticmethod
    def _current_effort_level() -> Optional[str]:
        try:
            from app.core.context.context import effort_level_context
            return effort_level_context.get()
        except Exception as exc:
            logger.debug(f"[PoolRouter] Could not read effort_level_context: {exc}")
            return None

    def resolve_workflow_pattern(
        self,
        role: str,
        config: Optional[Dict[str, Any]] = None,
    ) -> str:
        """统一解析本回合编排模式 ('single_model' 或 'cascade')，避免调用方散落读取 YAML。"""
        complexity = "MEDIUM"
        effort_level = None
        if config and isinstance(config, dict):
            configurable = config.get("configurable", {})
            complexity = configurable.get("complexity") or "MEDIUM"
            effort_level = configurable.get("effort_level")
        if not effort_level:
            effort_level = self._current_effort_level()
        try:
            from app.infra.routing_policy import get_routing_policy
            return get_routing_policy().resolve_workflow_pattern(
                role,
                complexity=complexity,
                effort_level=effort_level,
            )
        except Exception as exc:
            logger.debug(f"[PoolRouter] Workflow pattern resolution fallback to cascade: {exc}")
            return "cascade"

    def get_llm_from_pool(
        self,
        pool_id: str,
        _visited: Optional[set] = None,
        *,
        role: Optional[str] = None,
        rule: Any = None,
        principal_role: Optional[str] = None,
    ) -> Tuple[Any, str]:
        """从指定算力池选出最优主节点，并将其余健康备选节点挂载为 `with_fallbacks` 降级链。"""
        visited = set(_visited or ())
        visited.add(pool_id)
        active_role = principal_role if principal_role is not None else self._current_principal_role()
        active_rule = rule if rule is not None else self._resolve_rule(role)
        rule_id = getattr(active_rule, "rule_id", "") if active_rule else ""
        if rule_id and hasattr(self.usage_tracker, "record_rule_hit"):
            self.usage_tracker.record_rule_hit(rule_id)

        selected_ep = self.pool_manager.select_best_endpoint(
            pool_id,
            principal_role=active_role,
            rule=active_rule,
        )
        if not selected_ep:
            pool_cfg = self.pool_manager.pools.get(pool_id)
            fb_pool = getattr(pool_cfg, "fallback_pool", None) if pool_cfg else None
            if fb_pool and fb_pool not in visited:
                logger.info(f"🔀 [PoolRouter] 池 {pool_id} 无可用端点，自动切换至 fallback_pool={fb_pool}")
                if hasattr(self.usage_tracker, "record_routing_fallback"):
                    self.usage_tracker.record_routing_fallback(pool_id, fb_pool, "pool_exhausted", rule_id=rule_id)
                return self.get_llm_from_pool(
                    fb_pool,
                    _visited=visited,
                    role=role,
                    rule=active_rule,
                    principal_role=active_role,
                )
            raise ValueError(f"!!! [算力枯竭] 池 {pool_id} 及其降级链已全部失效。")

        main_llm = self.llm_factory.create_llm(selected_ep.id, selected_ep)
        pool = self.pool_manager.pools.get(pool_id)
        fallback_objects = []
        if pool:
            for ep in pool.endpoints:
                if ep.id != selected_ep.id:
                    if getattr(ep, "weight", 1) <= 0 or getattr(ep, "daily_quota", 1) <= 0:
                        continue
                    is_safe, _, _, msg = self.usage_tracker.check_limit(ep.id)
                    if is_safe:
                        f_llm = self.llm_factory.create_llm(ep.id, ep)
                        if f_llm:
                            fallback_objects.append(f_llm)
                    elif hasattr(self.usage_tracker, "record_routing_skip"):
                        reason = "rate_limit" if ("RPM" in msg or "TPM" in msg) else "quota"
                        self.usage_tracker.record_routing_skip(ep.id, reason, rule_id=rule_id)

        if main_llm is None:
            if fallback_objects:
                if hasattr(self.usage_tracker, "record_routing_fallback"):
                    self.usage_tracker.record_routing_fallback(selected_ep.id, "fallback_chain", "create_failed", rule_id=rule_id)
                main_llm = fallback_objects.pop(0)
            else:
                raise ValueError(f"!!! [算力枯竭] 节点 {selected_ep.id} 及备选节点均未能成功创建 LLM。")

        if fallback_objects:
            return main_llm.with_fallbacks(fallback_objects), selected_ep.id
        return main_llm, selected_ep.id

    def get_adaptive_llm(self, model_id: Optional[str] = None, require_tools: bool = True) -> Tuple[Any, str]:
        """获取自适应降级 LLM 实例：指定 `model_id` 时精确匹配端点，否则按工具支持需求路由至 `tier-1-chat` 或 `tier-2-chat`。"""
        if model_id:
            for pool in self.pool_manager.pools.values():
                for ep in pool.endpoints:
                    if ep.id == model_id or ep.model_name == model_id:
                        return self.llm_factory.create_llm(ep.id, ep), ep.id
        pool_id = "tier-1-chat" if require_tools else "tier-2-chat"
        return self.get_llm_from_pool(pool_id)

    _DEFAULT_STICKY_HISTORY_TOKEN_THRESHOLD = 8000

    def _is_endpoint_eligible(self, model_id: str, principal_role: Optional[str]) -> bool:
        """检查指定端点是否存在、未冷却、未限流且通过白名单与 RBAC。"""
        ep = self.pool_manager.get_endpoint_config(model_id) if hasattr(self.pool_manager, "get_endpoint_config") else None
        if ep is None:
            for pool in self.pool_manager.pools.values():
                for candidate in pool.endpoints:
                    if candidate.id == model_id or candidate.model_name == model_id:
                        ep = candidate
                        break
                if ep is not None:
                    break
        if ep is None:
            return False

        if getattr(ep, "weight", 1) <= 0 or getattr(ep, "daily_quota", 1) <= 0:
            return False

        state = self.pool_manager.states.get(ep.id)
        if state and state.is_cooling and time.time() < state.cooldown_until:
            return False

        try:
            from app.infra.routing_policy import get_routing_policy
            if not get_routing_policy().is_model_admin_allowed(ep.id, ep.model_name):
                return False
        except Exception as exc:
            logger.debug(f"[PoolRouter] Admin allowlist check skipped for {ep.id}: {exc}")

        if hasattr(self.pool_manager, "_is_rbac_model_allowed"):
            if not self.pool_manager._is_rbac_model_allowed(ep, principal_role):
                return False

        is_safe, _, _, _ = self.usage_tracker.check_limit(ep.id)
        return bool(is_safe)

    def _should_keep_root_model(
        self,
        root_model: Optional[str],
        *,
        complexity: str,
        history_tokens: int,
        threshold: int,
        active_rule: Any,
        principal_role: Optional[str],
        allow_upgrade_on_high: bool = True,
    ) -> bool:
        """默认保留会话根模型以保护 Prompt Cache；仅在健康失效或允许升级且短历史跃升 HIGH 时切换。"""
        if not root_model:
            return False
        if not self._is_endpoint_eligible(root_model, principal_role):
            return False
        preferred = getattr(active_rule, "preferred_endpoint", None) if active_rule else None
        if (
            allow_upgrade_on_high
            and complexity.upper() == "HIGH"
            and history_tokens < threshold
            and preferred
            and preferred != root_model
        ):
            return False
        return True

    async def get_llm_by_role(
        self,
        role: str,
        retry_count: int = 0,
        config: Optional[Dict[str, Any]] = None,
    ) -> Tuple[Any, str]:
        """异步高可用角色路由：支持运行时 `model_override`、`effort_level` 三档预设、会话 `root_model` 粘性保留及冷却节点切换。"""
        model_override = None
        complexity = "MEDIUM"
        root_model = None
        history_tokens = 0
        effort_level = None
        explicit_threshold = None
        if config and isinstance(config, dict):
            configurable = config.get("configurable", {})
            model_override = configurable.get("model_override")
            complexity = configurable.get("complexity") or "MEDIUM"
            root_model = configurable.get("root_model")
            history_tokens = int(configurable.get("history_tokens") or 0)
            effort_level = configurable.get("effort_level")
            if configurable.get("sticky_history_token_threshold") is not None:
                explicit_threshold = int(configurable["sticky_history_token_threshold"])
        if not effort_level:
            effort_level = self._current_effort_level()

        preset = self._resolve_effort_preset(effort_level)
        sticky_threshold = (
            explicit_threshold
            if explicit_threshold is not None
            else (
                preset.sticky_history_token_threshold
                if preset is not None
                else self._DEFAULT_STICKY_HISTORY_TOKEN_THRESHOLD
            )
        )
        allow_upgrade_on_high = preset.allow_upgrade_on_high if preset is not None else True

        active_role = self._current_principal_role()
        active_rule = self._resolve_rule(role, complexity=complexity, effort_level=effort_level)
        rule_id = getattr(active_rule, "rule_id", "") if active_rule else ""

        # 1. 初始寻址
        if model_override:
            llm, m_id = self.get_adaptive_llm(model_id=model_override)
        elif retry_count == 0 and self._should_keep_root_model(
            root_model,
            complexity=complexity,
            history_tokens=history_tokens,
            threshold=sticky_threshold,
            active_rule=active_rule,
            principal_role=active_role,
            allow_upgrade_on_high=allow_upgrade_on_high,
        ):
            logger.info(f"🧲 [StickyAffinity] 默认保留会话根模型: {root_model} (role={role}, complexity={complexity})")
            if hasattr(self.usage_tracker, "record_rule_hit"):
                self.usage_tracker.record_rule_hit("sticky.root_model_kept")
            llm, m_id = self.get_adaptive_llm(model_id=root_model)
        else:
            role_cfg = self.pool_manager.roles.get(role)
            preferred = (
                getattr(active_rule, "preferred_endpoint", None)
                or (getattr(role_cfg, "preferred_endpoint", None) if role_cfg else None)
            )
            if preferred and retry_count == 0:
                logger.info(f"📍 [Role-Binding] 角色 {role} 优先绑定端点: {preferred} (rule={rule_id})")
                if rule_id and hasattr(self.usage_tracker, "record_rule_hit"):
                    self.usage_tracker.record_rule_hit(rule_id)
                llm, m_id = self.get_adaptive_llm(model_id=preferred)
            else:
                pool_id = (
                    getattr(active_rule, "pool", None)
                    or (role_cfg.pool if role_cfg else "tier-1-chat")
                )
                llm, m_id = self.get_llm_from_pool(pool_id, role=role, rule=active_rule)
            if retry_count == 0 and root_model and m_id != root_model and hasattr(self.usage_tracker, "record_routing_fallback"):
                self.usage_tracker.record_routing_fallback(root_model, m_id, "root_model_switched", rule_id=rule_id)

        # 2. 快速冷却状态过滤
        if retry_count > 5:
            raise ValueError(f"All nodes for role {role} are banned.")

        state = self.pool_manager.states.get(m_id)
        if state and state.is_cooling and time.time() < state.cooldown_until:
            logger.warning(f"[FastCheck] Node {m_id} still in cooldown, switching.")
            if hasattr(self.usage_tracker, "record_routing_skip"):
                self.usage_tracker.record_routing_skip(m_id, "cooling", rule_id=rule_id)
            if hasattr(self.usage_tracker, "record_routing_fallback"):
                self.usage_tracker.record_routing_fallback(m_id, role, "cooldown", rule_id=rule_id)
            return await self.get_llm_by_role(role, retry_count + 1, config)

        logger.debug(f"[FastCheck] Node {m_id} is ready (rule={rule_id}).")
        return llm, m_id
