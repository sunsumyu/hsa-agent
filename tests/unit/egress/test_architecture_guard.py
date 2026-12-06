"""[出口门禁守卫] 架构约束：协议帧、SSE 包与过滤函数只在出口包内使用；任何位置不得读取 X-User-Role。

新增出口而不经过出口门禁时，这里会先失败（死门禁，见 AGENTS.md 第 6 条）。
"""

import ast
import pathlib

import pytest

APP_ROOT = pathlib.Path(__file__).resolve().parents[3] / "app"
EGRESS = "api/egress"
RENDERER = "api/stream_protocol_renderer.py"
SSE_CONTRACT = "api/events/sse_contract.py"
TEXT_FILTERS = "skills/security/protocol_filter.py"


def _python_files():
    for path in sorted(APP_ROOT.rglob("*.py")):
        if "__pycache__" not in path.parts:
            yield path


def _rel(path):
    return path.relative_to(APP_ROOT).as_posix()


def _allowed(path, allowed):
    key = _rel(path)
    return any(key == entry or key.startswith(entry + "/") for entry in allowed)


def _called_name(node):
    if isinstance(node.func, ast.Attribute):
        return node.func.attr
    if isinstance(node.func, ast.Name):
        return node.func.id
    return None


def _violations(call_names=(), fstring_hints=(), allowed=()):
    """扫描 app/ 下对指定函数的调用，以及含指定片段的 f-string，返回允许范围之外的位置。"""
    found = []
    for path in _python_files():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        nodes = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and _called_name(node) in call_names:
                nodes.append((node.lineno, _called_name(node)))
            elif isinstance(node, ast.JoinedStr):
                literal = "".join(str(v.value) for v in node.values if isinstance(v, ast.Constant))
                if any(all(part in literal for part in hint) for hint in fstring_hints):
                    nodes.append((node.lineno, literal[:40]))
        if nodes and not _allowed(path, allowed):
            found.extend(f"{_rel(path)}:{lineno} {what}" for lineno, what in nodes)
    return found


TEXT_FILTER_MODULES = {"app.skills.security.protocol_filter", "app.skills.security"}
# 出口过滤原语（strip_technical_meta_sentences 另被报告生成侧用作文本清洁，不在此列）
EGRESS_FILTER_PRIMITIVES = {"sanitize", "sanitize_thought", "sanitize_answer_text", "ProtocolInterceptor", "StreamTextGuard"}


@pytest.mark.parametrize(
    "call_names,allowed",
    [
        ({"to_sse_packet"}, (EGRESS,)),
        ({"SSEEvent"}, (EGRESS, SSE_CONTRACT)),
    ],
)
def test_protocol_primitives_are_only_used_inside_the_gate(call_names, allowed):
    """包外调用这些原语 = 绕过出口门禁自行拼帧。"""
    assert _violations(call_names=call_names, allowed=allowed) == []


def test_text_filters_are_only_used_inside_the_gate():
    """从 protocol_filter 导入的出口过滤原语只允许出口包与过滤模块自身调用。

    按导入名精确匹配，避免误伤其它模块里的同名无关符号（如可观测层的 PIISanitizer.sanitize、
    安全包一并导出的 SQLGuardian / SecurityViolationError）。
    """
    offenders = []
    for path in _python_files():
        if _allowed(path, (EGRESS, TEXT_FILTERS)):
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        imported = {
            alias.asname or alias.name
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom) and node.module in TEXT_FILTER_MODULES
            for alias in node.names
        } & EGRESS_FILTER_PRIMITIVES
        offenders.extend(
            f"{_rel(path)}:{node.lineno} {node.func.id}"
            for node in ast.walk(tree)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in imported
        )
    assert offenders == []


def test_protocol_frames_are_only_assembled_inside_the_gate():
    # 过滤原语需还原它在过滤期间保护的白名单报告标记，属既有标记的还原而非新帧拼装
    hints = [("[[[",), (":::thought",), (":::sql_trace",), ("event: ", "data: ")]
    assert _violations(fstring_hints=hints, allowed=(EGRESS, RENDERER, SSE_CONTRACT, TEXT_FILTERS)) == []


def _role_header_reads():
    reads = []
    for path in _python_files():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Constant) or not isinstance(node.value, str):
                continue
            if node.value.strip().lower() != "x-user-role":
                continue
            # 只关心被当作请求头键使用的字面量（调用实参 / 下标键），注释与文档说明不算
            for parent in ast.walk(tree):
                if isinstance(parent, ast.Call) and node in parent.args:
                    reads.append(f"{_rel(path)}:{node.lineno}")
                elif isinstance(parent, ast.Subscript) and node in ast.walk(parent.slice):
                    reads.append(f"{_rel(path)}:{node.lineno}")
    return sorted(set(reads))


def test_no_code_trusts_the_client_supplied_role_header():
    """特权只来自服务端令牌或本机直连；客户端自报的 X-User-Role 不再是任何判据。"""
    assert _role_header_reads() == []


def test_removed_header_based_admin_flag_stays_removed():
    references = [
        f"{_rel(path)}:{node.lineno}"
        for path in _python_files()
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, ast.Name) and node.id == "is_admin_debug_request"
    ]
    assert references == []


def test_entry_point_registers_the_plane_guard():
    tree = ast.parse((APP_ROOT / "main.py").read_text(encoding="utf-8"))
    registered = any(
        isinstance(node, ast.Call) and _called_name(node) == "register_plane_guard"
        for node in ast.walk(tree)
    )
    cors_line = next(node.lineno for node in ast.walk(tree) if isinstance(node, ast.Call) and _called_name(node) == "add_middleware")
    guard_line = next(node.lineno for node in ast.walk(tree) if isinstance(node, ast.Call) and _called_name(node) == "register_plane_guard")
    assert registered and guard_line < cors_line, "分面守卫须先于 CORS 注册，使 403 响应携带跨域头"
