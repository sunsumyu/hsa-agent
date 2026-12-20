"""
app/api/egress/policy.py
========================
[出口门禁 / SSOT] 出站策略唯一事实源

唯一一处定义「谁能看哪类内容」「哪些节点产出交付正文」「哪些路由属于用户面」。
新增事件类型、带内标签、交付节点或路由时必须在此登记，否则
tests/unit/egress 守卫测试失败；运行期未登记的内容一律按内部内容拦截（默认拒绝）。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Dict, FrozenSet, Optional, Tuple

from app.api.egress.contracts import Audience, ContentClass
from app.api.events.sse_contract import SSEEventType

# ──────────────────────────────────────────────────────────────
# 1. 受众策略：谁能看哪类内容（每个受众 × 级别都必须有显式结论）
# ──────────────────────────────────────────────────────────────
EGRESS_POLICY: Dict[Audience, FrozenSet[ContentClass]] = {
    Audience.END_USER: frozenset(
        {ContentClass.ANSWER, ContentClass.PROGRESS, ContentClass.TITLE, ContentClass.CONTROL}
    ),
    Audience.ADMIN: frozenset(ContentClass),  # 管理员调试视图：全量
}

# 2. 事件类型 → 允许承载的级别（防止给思维链贴「阶段状态」标签绕过策略）
#    MESSAGE 允许承载 DIAGNOSTIC：带内文本流里管理员专属的说明性文本只能走文本通道，
#    而 DIAGNOSTIC 对普通用户始终不可见，不放宽任何用户可见面。
EVENT_ALLOWED_CLASSES: Dict[SSEEventType, FrozenSet[ContentClass]] = {
    SSEEventType.ENGINE: frozenset({ContentClass.DIAGNOSTIC}),
    SSEEventType.VERSION: frozenset({ContentClass.DIAGNOSTIC}),
    SSEEventType.STATUS: frozenset({ContentClass.PROGRESS}),
    SSEEventType.THOUGHT: frozenset({ContentClass.REASONING, ContentClass.NODE_INTERMEDIATE}),
    SSEEventType.MESSAGE: frozenset({ContentClass.ANSWER, ContentClass.DIAGNOSTIC}),
    SSEEventType.RESOURCE: frozenset({ContentClass.TELEMETRY}),
    SSEEventType.ACTION: frozenset({ContentClass.TOOL_IO}),
    SSEEventType.SESSION_TITLE: frozenset({ContentClass.TITLE}),
    SSEEventType.ERROR: frozenset({ContentClass.DIAGNOSTIC}),
    SSEEventType.DONE: frozenset({ContentClass.CONTROL}),
}

# 3. 交付节点：只有这些节点的输出才属于交付正文，其余节点文本一律按中间文本处理
#    基础底座默认为空集合，由已启用的 DomainPlugin 通过 register_domain_egress_spec 注册。
DELIVERABLE_NODES: FrozenSet[str] = frozenset()

# 4. 带内暗号帧 → 级别（渲染器产出的既定帧文本在出口处按此定级）
LEGACY_TAG_CLASS: Dict[str, ContentClass] = {
    "STATUS": ContentClass.PROGRESS,
    "MOVE": ContentClass.TOOL_IO,
    "SCHEMA": ContentClass.TOOL_IO,
    "LOGIC": ContentClass.TOOL_IO,
    "SQL": ContentClass.TOOL_IO,
    "BOOKSHELF": ContentClass.TOOL_IO,
    "THOUGHT": ContentClass.TOOL_IO,
    "RESOURCE": ContentClass.TELEMETRY,
    "ENGINE": ContentClass.DIAGNOSTIC,
    "VERSION": ContentClass.DIAGNOSTIC,
}
LEGACY_CONTAINER_CLASS: Dict[str, ContentClass] = {":::sql_trace": ContentClass.TOOL_IO}
_LEGACY_FRAME_RE = re.compile(r"^\s*(?:\[\[\[([A-Z_]+):|(:::[a-z_]+))")


def legacy_frame_class(frame: str) -> ContentClass:
    """既定带内帧 → 内容级别；无法识别的帧一律按工具级内部内容处理（默认拒绝）。"""
    match = _LEGACY_FRAME_RE.match(frame or "")
    if not match:
        return ContentClass.TOOL_IO
    if match.group(1):
        return LEGACY_TAG_CLASS.get(match.group(1), ContentClass.TOOL_IO)
    return LEGACY_CONTAINER_CLASS.get(match.group(2), ContentClass.TOOL_IO)


# ──────────────────────────────────────────────────────────────
# 5. 交付正文整文门禁的过滤档位
# ──────────────────────────────────────────────────────────────
@dataclass(frozen=True)
class AnswerProfile:
    """只作用于完整文本；协议标签始终剥离。"""

    leak_patterns: bool = False            # 工具调用回显与模型草稿短语
    mask_identifiers: bool = False         # 物理表名、下划线标识符
    mask_sql_keywords: bool = False        # SQL 关键字
    drop_tech_meta_sentences: bool = False # 泄露库表元语的中文句子


ANSWER_PROFILES: Dict[str, AnswerProfile] = {}
DEFAULT_ANSWER_PROFILE = AnswerProfile(True, True, True, True)  # 未登记的域一律按最严档位


def answer_profile_for(domain: Optional[str]) -> AnswerProfile:
    return ANSWER_PROFILES.get(domain or "", DEFAULT_ANSWER_PROFILE)


# ──────────────────────────────────────────────────────────────
# 6. 路由分面：用户面 (user) / 运维面 (ops)
# ──────────────────────────────────────────────────────────────
USER_PLANE = "user"
OPS_PLANE = "ops"
API_NAMESPACES: Tuple[str, ...] = ("/agent/", "/api/", "/palace/", "/docs", "/redoc", "/openapi.json")
PASS_THROUGH_PREFIXES: Tuple[str, ...] = ()

# 用户面 / 运维面路由分面清单：唯一事实源为 configs/governance_policy.yaml 的 egress.*，
# 在模块加载时由 sync_governance_egress_routes() 注入。
# 此处保留空元组作为 fail-closed 初值：若策略配置加载失败，所有 API 路由默认归运维面（403）。
USER_PLANE_ROUTES: Tuple[Tuple[str, str], ...] = ()
OPS_PLANE_ROUTES: Tuple[Tuple[str, str], ...] = ()

ROUTE_PLANE: Tuple[Tuple[str, str, str], ...] = tuple(
    [(method, path, USER_PLANE) for method, path in USER_PLANE_ROUTES]
    + [(method, path, OPS_PLANE) for method, path in OPS_PLANE_ROUTES]
)

_TEMPLATE_ARG_RE = re.compile(r"\{[^/]+\}")


def normalize_api_path(path: str) -> str:
    """归一路径前导与末尾斜杠。"""
    cleaned = "/" + (path or "").lstrip("/")
    if len(cleaned) > 1 and cleaned.endswith("/"):
        cleaned = cleaned[:-1]
    return cleaned


def _template_pattern(template: str) -> "re.Pattern[str]":
    """路径模板 → 正则：{arg} 段匹配单个路径段，其余按字面量匹配。"""
    literals = _TEMPLATE_ARG_RE.split(template)
    return re.compile(
        "".join(
            re.escape(part) + ("[^/]+" if idx < len(literals) - 1 else "")
            for idx, part in enumerate(literals)
        )
    )


_COMPILED_ROUTE_RULES: Tuple[Tuple[str, "re.Pattern[str]", str], ...] = tuple(
    (method, _template_pattern(path), plane) for method, path, plane in ROUTE_PLANE
)


def is_api_request(path: str) -> bool:
    return path.startswith(API_NAMESPACES)


def classify_request(method: str, raw_path: str) -> Optional[str]:
    """请求 → 分面。返回 None 表示不是 API 请求（静态资源 / 单页应用），不归分面守卫管辖。"""
    path = normalize_api_path(raw_path)
    if not is_api_request(path):
        return None
    for prefix in PASS_THROUGH_PREFIXES:
        if path == prefix or path.startswith(prefix + "/"):
            return USER_PLANE
    if any(segment in (".", "..") for segment in path.split("/")):
        return OPS_PLANE  # 含相对段的路径无法可靠归类，按最严处理
    for rule_method, pattern, plane in _COMPILED_ROUTE_RULES:
        if rule_method == method and pattern.fullmatch(path):
            return plane
    return OPS_PLANE  # 未登记的 API 路由默认按运维面处理（默认拒绝）


def registered_route_plane(method: str, template: str) -> Optional[str]:
    """已注册路由的分面（供守卫测试逐条核对；未登记返回 None）。"""
    for rule_method, rule_path, plane in ROUTE_PLANE:
        if rule_method == method and rule_path == template:
            return plane
    return None


def register_domain_egress_spec(spec) -> None:
    """将已启用 DomainPlugin 声明的出站策略增量合并进全局策略表。"""
    global DELIVERABLE_NODES, API_NAMESPACES, PASS_THROUGH_PREFIXES, ROUTE_PLANE, _COMPILED_ROUTE_RULES
    if getattr(spec, "answer_profiles", None):
        ANSWER_PROFILES.update(spec.answer_profiles)
    if getattr(spec, "deliverable_nodes", None):
        DELIVERABLE_NODES = DELIVERABLE_NODES | frozenset(spec.deliverable_nodes)
    if getattr(spec, "api_namespaces", None):
        API_NAMESPACES = tuple(dict.fromkeys(API_NAMESPACES + tuple(spec.api_namespaces)))
    if getattr(spec, "pass_through_prefixes", None):
        PASS_THROUGH_PREFIXES = tuple(dict.fromkeys(PASS_THROUGH_PREFIXES + tuple(spec.pass_through_prefixes)))
    extra_rules = tuple(
        [(m, p, USER_PLANE) for m, p in getattr(spec, "user_plane_routes", ())]
        + [(m, p, OPS_PLANE) for m, p in getattr(spec, "ops_plane_routes", ())]
    )
    if extra_rules:
        existing = set(ROUTE_PLANE)
        new_rules = tuple(r for r in extra_rules if r not in existing)
        if new_rules:
            ROUTE_PLANE = ROUTE_PLANE + new_rules
            _COMPILED_ROUTE_RULES = _COMPILED_ROUTE_RULES + tuple(
                (m, _template_pattern(p), pl) for m, p, pl in new_rules
            )


def sync_governance_egress_routes() -> None:
    """Sync user_plane / ops_plane routes from GovernancePolicy when available."""
    global USER_PLANE_ROUTES, OPS_PLANE_ROUTES, ROUTE_PLANE, _COMPILED_ROUTE_RULES
    try:
        from app.core.governance.policy_engine import get_governance_policy

        cfg = get_governance_policy().egress
    except Exception as exc:
        from loguru import logger

        logger.warning("[Egress] Failed to load governance egress routes (failing closed to OPS_PLANE): {}", exc)
        return
    if cfg.user_plane_routes or cfg.ops_plane_routes:
        USER_PLANE_ROUTES = cfg.user_plane_routes
        OPS_PLANE_ROUTES = cfg.ops_plane_routes
        ROUTE_PLANE = tuple(
            [(m, p, USER_PLANE) for m, p in USER_PLANE_ROUTES]
            + [(m, p, OPS_PLANE) for m, p in OPS_PLANE_ROUTES]
        )
        _COMPILED_ROUTE_RULES = tuple(
            (m, _template_pattern(p), pl) for m, p, pl in ROUTE_PLANE
        )


def sync_domain_egress_policies() -> None:
    """从 DomainRegistry 同步所有已启用域的出站策略。"""
    from cores.domains.registry import DomainRegistry

    for plugin in DomainRegistry.get_plugins():
        register_domain_egress_spec(plugin.get_egress_spec())


sync_governance_egress_routes()
sync_domain_egress_policies()
