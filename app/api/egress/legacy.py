"""
app/api/egress/legacy.py
=========================
[出口门禁] 带内暗号帧（legacy in-band）的既定格式

协调器只声明条目的语义（级别、事件、载荷），帧文本一律在此拼装。
除本模块与 app/api/stream_protocol_renderer.py（3D 联动帧）外，
app/ 下不得再出现协议帧的拼装（由 tests/unit/egress/test_architecture_guard.py 锁定）。
"""

from __future__ import annotations


def status_frame(message: str) -> str:
    return f"[[[STATUS: {message}]]]\n\n"


def engine_frame(engine_id: str) -> str:
    return f"[[[ENGINE:{engine_id}]]]"


def version_frame(version: str) -> str:
    return f"[[[VERSION:{version}]]]"


def resource_frame(role: str, prompt: int, completion: int, cost: float = 0.0, prefix: str = "") -> str:
    """算力遥测帧。prefix 用于与前一帧保持既定的空行间隔。"""
    return (
        f"{prefix}[[[RESOURCE: {{'role': '{role}', 'cost': {cost}, "
        f"'prompt': {prompt}, 'completion': {completion}}}]]]\n\n"
    )
