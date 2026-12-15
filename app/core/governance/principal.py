"""Immutable request Principal contract."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from app.api.egress.contracts import Audience

AuthSource = Literal["jwt", "admin_token", "loopback_dev", "anonymous"]


@dataclass(frozen=True)
class Principal:
    user_id: str
    role: str
    tenant_id: str
    audience: Audience
    auth_source: AuthSource
