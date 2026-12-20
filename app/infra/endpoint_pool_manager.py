import os
import json
import time
import random
import sqlite3
from typing import Dict, List, Optional, Tuple, Any
from loguru import logger
from pydantic import BaseModel
from app.core.schemas import EndpointConfig, PoolConfig, RoleConfigV2, UsageStats
from app.infra.usage_tracker import usage_tracker

class EndpointState:
    """接入点实时状态追踪"""
    def __init__(self, cfg: EndpointConfig):
        self.config = cfg
        self.id = cfg.id
        self.stability = usage_tracker.get_stability_score(cfg.id)
        self.is_cooling = False
        self.cooldown_until = 0.0

    def refresh_stability(self):
        self.stability = usage_tracker.get_stability_score(self.id)

class EndpointPoolManager:
    def __init__(self, pool_config_path="configs/routing_policy.yaml",
                       role_config_path: Optional[str] = None):
        self.pool_config_path = pool_config_path
        self.role_config_path = role_config_path
        self.pools: Dict[str, PoolConfig] = {}
        self.roles: Dict[str, RoleConfigV2] = {}
        self.states: Dict[str, EndpointState] = {}
        self._load_all_configs()

    def _load_all_configs(self):
        """加载池化配置并执行增量数据库同步 [V178.9]（优先 configs/routing_policy.yaml 单一事实源）"""
        try:
            import hashlib
            from datetime import datetime
            from app.core.memory.manager import memory_hub
            
            # 1. 加载并同步池配置
            if self.pool_config_path and os.path.exists(self.pool_config_path):
                with open(self.pool_config_path, 'r', encoding='utf-8-sig') as f:
                    raw_content = f.read()
                if self.pool_config_path.lower().endswith((".yaml", ".yml")):
                    import yaml
                    from app.infra.routing_policy import RoutingPolicy
                    parsed = yaml.safe_load(raw_content) or {}
                    policy = RoutingPolicy.model_validate(parsed)
                    data = {"pools": policy.to_raw_pools_dict(), "roles": policy.to_raw_roles_dict()}
                else:
                    data = json.loads(raw_content)
                    
                # 增量哈希校验
                current_hash = hashlib.md5(raw_content.encode()).hexdigest()
                db = memory_hub.relational_storage
                
                need_sync = True
                with sqlite3.connect(db.db_path) as conn:
                    res = conn.execute("SELECT last_hash FROM config_meta WHERE config_name='endpoint_pools'").fetchone()
                    if res and res[0] == current_hash:
                        need_sync = False
                
                for p_id, p_cfg in (data.get("pools") or {}).items():
                    pool = PoolConfig(**p_cfg)
                    self.pools[p_id] = pool
                    for ep in pool.endpoints:
                        if ep.id not in self.states:
                            self.states[ep.id] = EndpointState(ep)
                        
                        # 执行增量数据库同步
                        if need_sync:
                            with sqlite3.connect(db.db_path) as conn:
                                conn.execute("""
                                    INSERT OR REPLACE INTO endpoint_configs 
                                    (id, pool_id, platform, model_name, weight, status, last_sync)
                                    VALUES (?, ?, ?, ?, ?, ?, ?)
                                """, (ep.id, p_id, ep.platform, ep.model_name, ep.weight, "ACTIVE", datetime.now().isoformat()))
                
                if need_sync:
                    with sqlite3.connect(db.db_path) as conn:
                        conn.execute("INSERT OR REPLACE INTO config_meta VALUES (?, ?, ?)", 
                                   ("endpoint_pools", current_hash, datetime.now().isoformat()))
                    logger.info("📡 [Sync] 配置已发生变更，已完成数据库增量同步。")

                if not self.role_config_path and isinstance(data.get("roles"), dict):
                    self.roles = {k: RoleConfigV2(**v) for k, v in data["roles"].items()}
            
            # [V200.0] 动态同步云端推理接入点配置
            self.sync_volcengine_endpoints()
            
            # 2. 兼容独立角色 JSON 配置
            if self.role_config_path and os.path.exists(self.role_config_path):
                with open(self.role_config_path, 'r', encoding='utf-8-sig') as f:
                    data = json.load(f)
                    self.roles = {k: RoleConfigV2(**v) for k, v in data.items()}
            
            logger.info(f"✅ [算力池] 已就绪: {len(self.pools)} 个池, {len(self.states)} 个接入点")
        except Exception as e:
            logger.error(f"加载池化配置失败: {e}")

    @staticmethod
    def _is_rbac_model_allowed(ep: EndpointConfig, principal_role: Optional[str]) -> bool:
        """检查当前主体角色是否被 GovernancePolicy.roles.*.allowed_models 允许访问该模型。"""
        if not principal_role:
            return True
        try:
            from app.core.governance.policy_engine import get_governance_policy
            role_policy = get_governance_policy().roles.get(principal_role)
            if role_policy is None:
                return True
            allowed = role_policy.allowed_models
            if not allowed or "*" in allowed:
                return True
            return ep.id in allowed or ep.model_name in allowed
        except Exception as exc:
            logger.debug(f"[EndpointPoolManager] RBAC model check fallback open for {principal_role}: {exc}")
            return True

    def _skip(self, model_id: str, reason: str, rule_id: str, record_skips: bool) -> None:
        if record_skips:
            usage_tracker.record_routing_skip(model_id, reason, rule_id=rule_id)

    def _score_endpoint(
        self,
        ep: EndpointConfig,
        effective_stability: float,
        quota_factor: float,
        max_cost: float,
        rule: Any,
        routing_policy: Any,
    ) -> float:
        """综合健康度、任务能力匹配度与归一化成本计算排序分。"""
        if rule is None:
            return ep.weight * effective_stability * quota_factor

        req_caps = set(getattr(rule, "required_capabilities", ()) or ())
        ep_caps = set(routing_policy.get_capabilities(ep.id)) if routing_policy else set()
        cap_match = (len(req_caps & ep_caps) / len(req_caps)) if req_caps else 1.0

        unit_cost = max(0.0, float(getattr(ep, "input_cost_1k", 0.0)) + float(getattr(ep, "output_cost_1k", 0.0)))
        cost_score = 1.0 - (unit_cost / max_cost) if max_cost > 0 else 1.0

        blended = (
            float(getattr(rule, "health_weight", 0.5)) * effective_stability
            + float(getattr(rule, "capability_weight", 0.3)) * cap_match
            + float(getattr(rule, "cost_weight", 0.2)) * cost_score
        )
        return max(0.01, blended) * ep.weight * quota_factor

    def rank_candidates(
        self,
        pool_id: str,
        *,
        principal_role: Optional[str] = None,
        rule: Any = None,
        record_skips: bool = True,
    ) -> List[Tuple[EndpointConfig, float]]:
        """筛选健康且有权限的候选端点，并按「健康度 × 能力 × 成本」综合降序排列。"""
        pool = self.pools.get(pool_id)
        if not pool:
            return []

        now = time.time()
        rule_id = getattr(rule, "rule_id", "") if rule else ""
        try:
            from app.infra.routing_policy import get_routing_policy
            routing_policy = get_routing_policy()
        except Exception as exc:
            logger.debug(f"[EndpointPoolManager] Routing policy unavailable: {exc}")
            routing_policy = None

        max_cost = max(
            (max(0.0, float(ep.input_cost_1k) + float(ep.output_cost_1k)) for ep in pool.endpoints),
            default=0.0,
        )

        ranked: List[Tuple[EndpointConfig, float]] = []
        for ep in pool.endpoints:
            if getattr(ep, "weight", 1) <= 0 or getattr(ep, "daily_quota", 1) <= 0:
                self._skip(ep.id, "disabled", rule_id, record_skips)
                continue

            if routing_policy and not routing_policy.is_model_admin_allowed(ep.id, ep.model_name):
                self._skip(ep.id, "admin_allowlist_denied", rule_id, record_skips)
                continue

            if not self._is_rbac_model_allowed(ep, principal_role):
                self._skip(ep.id, "rbac_denied", rule_id, record_skips)
                continue

            state = self.states.get(ep.id)
            if not state or (state.is_cooling and now < state.cooldown_until):
                self._skip(ep.id, "cooling", rule_id, record_skips)
                continue

            api_key = os.getenv(ep.api_key_env) if ep.api_key_env else None
            if not api_key:
                api_key = os.getenv("LLM_API_KEY")
            if not api_key:
                self._skip(ep.id, "missing_key", rule_id, record_skips)
                continue

            is_safe, usage, quota, msg = usage_tracker.check_limit(ep.id)
            if not is_safe:
                reason = "rate_limit" if ("RPM" in msg or "TPM" in msg) else ("quota" if "额度" in msg or "RPD" in msg else "unhealthy")
                self._skip(ep.id, reason, rule_id, record_skips)
                continue

            state.refresh_stability()
            effective_stability = max(state.stability, 0.05)
            remaining_ratio = 1.0 - (usage / quota) if quota > 0 else 0
            quota_factor = 0.3 if remaining_ratio < 0.2 else (0.05 if remaining_ratio < 0.05 else 1.0)
            score = self._score_endpoint(ep, effective_stability, quota_factor, max_cost, rule, routing_policy)
            if score > 0:
                ranked.append((ep, score))

        ranked.sort(key=lambda item: item[1], reverse=True)
        return ranked

    def select_best_endpoint(
        self,
        pool_id: str,
        *,
        principal_role: Optional[str] = None,
        rule: Any = None,
        _visited: Optional[set] = None,
    ) -> Optional[EndpointConfig]:
        """[V66.0] 企业级路由：家族优先 + RBAC/白名单过滤 + 健康/能力/成本综合排序 + 额度平滑"""
        pool = self.pools.get(pool_id)
        if not pool:
            return None

        visited = set(_visited or ())
        visited.add(pool_id)
        rule_id = getattr(rule, "rule_id", "") if rule else ""

        ranked = self.rank_candidates(pool_id, principal_role=principal_role, rule=rule, record_skips=True)
        if not ranked:
            if pool.fallback_pool and pool.fallback_pool not in visited:
                logger.warning(f"⚠️ [池化降级] 池 {pool_id} 家族全灭，转向 {pool.fallback_pool}")
                usage_tracker.record_routing_fallback(pool_id, pool.fallback_pool, "pool_exhausted", rule_id=rule_id)
                return self.select_best_endpoint(
                    pool.fallback_pool,
                    principal_role=principal_role,
                    rule=rule,
                    _visited=visited,
                )
            return None

        family_groups: Dict[str, List[Tuple[EndpointConfig, float]]] = {}
        for ep, score in ranked:
            fam = ep.family or "default"
            family_groups.setdefault(fam, []).append((ep, score))

        best_family = max(family_groups.keys(), key=lambda f: sum(c[1] for c in family_groups[f]))
        candidates = family_groups[best_family]

        if os.getenv("AUDIT_STABLE_ROUTING", "false").lower() == "true" or rule is not None:
            best_ep = max(candidates, key=lambda c: c[1])[0]
            logger.info(f"🎯 [StableRouting] 确定性选择最高分节点: {best_ep.id} (rule={rule_id or 'default'})")
            return best_ep

        total_score = sum(c[1] for c in candidates)
        r = random.uniform(0, total_score)
        upto = 0.0
        for ep, score in candidates:
            if upto + score >= r:
                return ep
            upto += score

        return candidates[0][0]
    
    def get_endpoint_config(self, ep_id: str) -> Optional[EndpointConfig]:
        """[V178.9] 根据 ID 获取接入点静态配置"""
        state = self.states.get(ep_id)
        return state.config if state else None

    def record_failure(self, ep_id: str, reason: str):
        """[V66.0] 记录故障并进入冷却：区分 429 并发限流短退避与真实额度耗尽长熔断"""
        if ep_id in self.states:
            state = self.states[ep_id]
            state.is_cooling = True

            reason_lower = (reason or "").lower()
            is_quota_exhausted = any(sig in reason_lower for sig in ["quota", "exhausted", "balance", "403"])
            is_rate_limit = any(
                sig in reason_lower
                for sig in ["429", "rate", "rpm", "tpm", "too many requests", "concurrency", "并发", "流量控制"]
            )
            if is_quota_exhausted:
                cooldown = 7200
                mode_label = "长效"
            elif is_rate_limit:
                cooldown = 15
                mode_label = "并发短退避"
            else:
                cooldown = 60
                mode_label = "短效"

            state.cooldown_until = time.time() + cooldown
            disp_name = self.get_endpoint_display_name(ep_id)
            logger.warning(f"⛔ [节点熔断] {disp_name} 进入 {mode_label} 观察期 ({cooldown}s): {str(reason)[:100]}...")
            usage_tracker.record_failure(ep_id, reason)

    def record_success(self, ep_id: str):
        """成功后解除冷却并恢复信心"""
        if ep_id in self.states:
            state = self.states[ep_id]
            if state.is_cooling:
                disp_name = self.get_endpoint_display_name(ep_id)
                logger.info(f"✅ [节点复活] {disp_name} 提前解除封禁")
            state.is_cooling = False
            usage_tracker.record_success(ep_id)

    def get_endpoint_display_name(self, ep_id: str) -> str:
        """获取接入点的人类可读显示名（优先云端拉取的名称）"""
        state = self.states.get(ep_id)
        if state and state.config.display_name:
            return state.config.display_name
        return ep_id

    def sync_volcengine_endpoints(self):
        """[V200.0] 利用 IAM 秘钥，动态同步火山引擎的真实接入点名称与模型底座"""
        ak = os.getenv("VOLC_ACCESS_KEY")
        sk = os.getenv("VOLC_SECRET_KEY")
        if not ak or not sk:
            logger.info("ℹ️ [云端同步] 未配置 VOLC_ACCESS_KEY/VOLC_SECRET_KEY，跳过动态接入点同步")
            return

        try:
            import volcenginesdkcore
            import volcenginesdkark
            
            logger.info("🔄 [云端同步] 正在从火山引擎动态同步推理接入点...")
            configuration = volcenginesdkcore.Configuration()
            configuration.ak = ak
            configuration.sk = sk
            configuration.region = "cn-beijing"
            
            api_instance = volcenginesdkark.ARKApi(volcenginesdkcore.ApiClient(configuration))
            req = volcenginesdkark.ListEndpointsRequest()
            resp = api_instance.list_endpoints(req)
            
            if not resp.items:
                logger.info("ℹ️ [云端同步] 火山引擎未查询到任何推理接入点")
                return
                
            remote_endpoints = {}
            for item in resp.items:
                foundation_model = "unknown"
                if hasattr(item, 'model_reference') and item.model_reference:
                    ref = item.model_reference
                    if hasattr(ref, 'foundation_model') and ref.foundation_model:
                        fm = ref.foundation_model
                        if isinstance(fm, dict):
                            foundation_model = fm.get('name', 'unknown')
                        elif hasattr(fm, 'name'):
                            foundation_model = fm.name
                
                name = item.name
                try:
                    if isinstance(name, str):
                        # 尝试将 latin1 编码的乱码还原为 UTF-8
                        name = name.encode('latin1').decode('utf-8')
                except Exception as exc:
                    logger.debug(f"[EndpointPoolManager] Endpoint name latin1->utf8 decode skipped: {exc}")
                
                remote_endpoints[item.id] = {
                    "name": name,
                    "foundation_model": foundation_model
                }
                
            logger.info(f"✅ [云端同步] 成功同步 {len(remote_endpoints)} 个火山推理接入点: {list(remote_endpoints.keys())}")
            
            # 动态更新本地路由池与模型映射
            for pool in self.pools.values():
                for ep in pool.endpoints:
                    if ep.platform == "volcengine" and ep.model_name in remote_endpoints:
                        info = remote_endpoints[ep.model_name]
                        logger.info(f"🔄 [动态对齐] 本地配置 ID: {ep.id} -> 动态拉取名称: {info['name']} | 底座: {info['foundation_model']}")
                        
                        # 动态更新 Endpoint 属性
                        ep.display_name = info['name']
                        if info['foundation_model'] != 'unknown':
                            ep.family = info['foundation_model']
                            
        except Exception as e:
            logger.warning(f"⚠️ [云端同步] 动态同步火山接入点失败: {e}")

# Backward-compatible alias, delegates to DI container
from app.core.container import LazyProxy

endpoint_pool_manager = LazyProxy("endpoint_pool_manager")
